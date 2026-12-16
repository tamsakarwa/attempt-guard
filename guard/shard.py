"""One shard: decides when each debit may be attempted, records it, then sends it.

Order of work for every attempt:  pick -> COMMIT the attempt as PENDING -> send -> a final answer closes it.
A crash at any point leaves a PENDING attempt. PENDING is never treated as a failure: the shard asks the bank side for
the status with the same reference, and only a final answer can lead to another attempt.

The guard (bank health) can only DELAY an attempt. The attempt cap, the peak windows and the pacing live here, not in the
guard, so they still hold when the guard is off or dead.
"""
import heapq
from collections import Counter, defaultdict, deque
from contextlib import contextmanager
from zlib import crc32

from .health import OPEN, RAMP
from .policy import DAY, TEMPLATES, Config, back, hold_limit, in_peak, midnight, next_free
from .store import connect

FINAL = {'SUCCESS', 'TECH', 'BUSINESS', 'STOP'}


def validate(rows):
    """Refuse the whole batch if one row is wrong: a debit must never be dropped silently."""
    for r in rows:
        try:
            i, mer, bank, amt, tpl, t = r
            good = all(isinstance(x, str) and 0 < len(x.encode()) <= 64 for x in (i, mer, bank)) and type(amt) is int \
                and 0 < amt < 10 ** 12 and tpl in TEMPLATES and type(t) in (int, float) and 1e9 < t < 1e10
        except (TypeError, ValueError):
            good = False
        if not good:
            raise ValueError(f'bad debit: {ascii(r)[:200]}')


class Shard:
    def __init__(self, path, rail, cfg=Config(), guard=True, shards=1, durable=True, exclusive=False, wait=30, clock=None):
        self.db, self.rail, self.cfg, self.guard, self.shards = connect(path, durable, exclusive, wait), rail, cfg, guard, shards
        self.clock = clock                                             # re-read just before sending, if given
        self.snap, self.snap_at = {}, -1e18
        self.future, self.checks = [], []                              # heaps: (time, debit)
        self.ready = defaultdict(lambda: defaultdict(list))            # bank -> merchant -> heap(hold limit, ..., debit)
        self.turn = defaultdict(deque)                                 # bank -> merchants, taken in turn
        self.limits = defaultdict(Counter)                             # bank -> how many waiting debits have each hold limit
        self.n_ready = defaultdict(int)
        self.tokens, self.probed, self.health_out = {}, {}, []
        self.last_tick, self.gap = None, 0.0
        self.resending = set()                                         # recorded, never reached the bank, waiting to be sent
        self.stats = defaultdict(int)
        self._recover()

    @contextmanager
    def _tx(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
        except BaseException:
            self.db.execute('ROLLBACK')
            raise
        self.db.execute('COMMIT')

    def _recover(self):
        """Rebuild memory from the database after a start or a crash."""
        self.future = [(t, d) for d, t in self.db.execute("SELECT id, next_at FROM debits WHERE state='SCHEDULED'")]
        self.checks = [(t, d, n) for d, n, t in self.db.execute(
            "SELECT debit_id, n, check_at FROM attempts WHERE state='PENDING'")]
        heapq.heapify(self.future)
        heapq.heapify(self.checks)

    # -- input ------------------------------------------------------------------------------------------------
    def add(self, rows):
        """rows: (id, merchant, bank, amount in paise, template, first attempt time). Adding twice changes nothing."""
        validate(rows)
        new = []
        with self._tx():
            for i, mer, bank, amt, tpl, t in rows:
                t = next_free(t, self.cfg.peak_margin_s)
                r = (i, mer, bank, amt, tpl, len(TEMPLATES[tpl]) + 1, midnight(t) + self.cfg.hold_days * DAY, t)
                if self.db.execute("INSERT OR IGNORE INTO debits(id,merchant,bank,amount,template,cap,deadline,state,next_at) "
                                   "VALUES(?,?,?,?,?,?,?,'SCHEDULED',?)", r).rowcount:
                    new.append(r)
                elif self.db.execute('SELECT merchant,bank,amount,template,cap,deadline FROM debits WHERE id=?', (i,)).fetchone() != r[1:7]:
                    self._incident(t, i, 'same id sent again with different details: first version kept')
        for r in new:
            heapq.heappush(self.future, (r[7], r[0]))
        return len(new)

    def stop(self, d):
        """Mandate revoked or paused, or the merchant cancelled: no new attempt. One already sent still gets its result."""
        with self._tx():
            self.db.execute('UPDATE debits SET stop=1 WHERE id=?', (d,))
            self.db.execute("UPDATE debits SET state='STOPPED', next_at=NULL WHERE id=? AND state='SCHEDULED'", (d,))
        r = self.db.execute('SELECT state FROM debits WHERE id=?', (d,)).fetchone()
        return 'UNKNOWN_DEBIT' if r is None else 'STOPS_AFTER_OPEN_ATTEMPT' if r[0] in ('IN_FLIGHT', 'REVIEW') else r[0]

    def set_health(self, snap, now):
        if self.snap_at == -1e18:                                      # just started: a test that is already running was perhaps
            self.probed = {b: v[2] for b, v in snap.items()}           # sent before the restart, so wait for the next one
        self.snap, self.snap_at = snap, now

    # -- results ----------------------------------------------------------------------------------------------
    def results(self, events, now):
        """events: (event id, debit, n, outcome, code). Any order, any number of repeats."""
        if not events:
            return
        db, out = self.db, []
        with self._tx():
            for eid, d, n, outcome, code in events:
                if not db.execute('INSERT OR IGNORE INTO events VALUES(?)', (eid,)).rowcount:
                    self.stats['duplicate_events'] += 1
                    continue
                a = db.execute('SELECT state, sent_at, suspect FROM attempts WHERE debit_id=? AND n=?', (d, n)).fetchone()
                if a is None or outcome not in FINAL:
                    self.stats['ignored_events'] += 1
                elif a[0] in ('PENDING', 'REVIEW'):
                    self._close(d, n, outcome, code, a[1], a[2], now, out)
                elif outcome == 'SUCCESS' and a[0] != 'SUCCESS':
                    self._late_success(d, n, code, now)
                elif a[0] == 'SUCCESS' and outcome != 'SUCCESS':
                    self._incident(now, d, f'attempt {n}: the bank changed a success to {outcome}: reconcile')
        for t, d in out:
            heapq.heappush(self.future, (t, d))

    def _close(self, d, n, outcome, code, sent, suspect, now, out):
        db = self.db
        db.execute('UPDATE attempts SET state=?, code=?, check_at=NULL, suspect=0 WHERE debit_id=? AND n=?', (outcome, code, d, n))
        bank, tpl, cap, state, stop, deadline, mer = db.execute(
            'SELECT bank, template, cap, state, stop, deadline, merchant FROM debits WHERE id=?', (d,)).fetchone()
        if suspect:                                                    # the real answer replaces our suspicion
            self.health_out.append((bank, sent, 'TECH', -1, mer, n))
        if outcome == 'TECH':
            self.health_out.append((bank, sent, 'TECH', 1, mer, n))
        elif outcome in ('SUCCESS', 'BUSINESS'):
            self.health_out.append((bank, sent, 'UP', 1, mer, n))
        self.stats[outcome] += 1
        if state == 'SUCCEEDED':                                       # an earlier attempt turned out to be paid
            if outcome == 'SUCCESS':
                self._incident(now, d, 'two attempts succeeded: refund one')
            return
        t = None
        if outcome == 'SUCCESS':
            new = 'SUCCEEDED'
        elif code == 'too_late':
            new = 'EXPIRED'
            self._incident(now, d, f'attempt {n} never reached the bank and it is now too late to send')
        elif outcome == 'STOP' or stop:
            new = 'STOPPED'
        elif n >= cap:
            new = 'EXHAUSTED'
        else:                                                          # full gap after THIS attempt, so a delayed debit
            t = next_free(max(sent + TEMPLATES[tpl][n - 1], now), self.cfg.peak_margin_s)      # never burns attempts back to back
            new = 'SCHEDULED'
            if t > deadline + self.cfg.late_s:
                new, t = 'EXPIRED', None
                self._incident(now, d, 'the answer came too late for another attempt')
            else:
                out.append((t, d))
        db.execute('UPDATE debits SET state=?, next_at=? WHERE id=?', (new, t, d))

    def _late_success(self, d, n, code, now):
        """The bank first said 'failed', then 'paid'. Keep the money, cancel what has not been sent."""
        self.db.execute("UPDATE attempts SET state='SUCCESS', code=? WHERE debit_id=? AND n=?", (code, d, n))
        state = self.db.execute('SELECT state FROM debits WHERE id=?', (d,)).fetchone()[0]
        if state == 'SUCCEEDED':
            self._incident(now, d, 'two attempts succeeded: refund one')
        elif state in ('IN_FLIGHT', 'REVIEW'):
            self._incident(now, d, 'paid after a reported failure while another attempt is open: reconcile')
        self.db.execute("UPDATE debits SET state='SUCCEEDED', next_at=NULL WHERE id=?", (d,))
        self.stats['late_success'] += 1

    def _incident(self, now, d, what):
        self.db.execute('INSERT INTO incidents VALUES(?,?,?)', (now, d, what))
        self.stats['incidents'] += 1

    # -- unknown results --------------------------------------------------------------------------------------
    def check_status(self, now):
        """PENDING too long: ask for the status. Never a new attempt."""
        ask, after = [], self.cfg.status_after_s
        while self.checks and self.checks[0][0] <= now:
            due, d, n = heapq.heappop(self.checks)
            a = self.db.execute('SELECT a.checks, a.sent_at, a.resent, d.state, d.stop, d.bank, d.merchant, d.deadline, d.template, d.cap FROM attempts a '
                                "JOIN debits d ON d.id=a.debit_id WHERE a.debit_id=? AND a.n=? AND a.state='PENDING' AND a.check_at=?", (d, n, due)).fetchone()      # an older date: moved
            if a:
                ask.append((d, n, *a))
        if not ask:
            return
        answers = list(self.rail.status([x[:2] for x in ask], now))
        answers += [None] * (len(ask) - len(answers))                  # a short reply must not lose anyone
        final, resend, again = [], [], []                              # resend: (bank, merchant, queue item)
        with self._tx():
            for (d, n, k, sent, resent, state, stop, bank, mer, deadline, tpl, cap), ans in zip(ask, answers):
                if ans and ans[0] in FINAL:
                    final.append((f'status:{d}:{n}:{ans[0]}', d, n, ans[0], ans[1]))
                    continue
                if ans is None:                                        # our own status service did not answer: says nothing about
                    again.append((now + 60, d, n, k))                  # the bank, and does not use up a check
                    continue
                lost = ans[0] == 'NOT_FOUND'
                if lost and k >= 1 and not resent:                     # we stopped between 'recorded' and 'sent'
                    late = now > deadline + self.cfg.late_s
                    if state != 'IN_FLIGHT' or stop or late:           # paid, cancelled or too late meanwhile: do not send it at all
                        final.append((f'never:{d}:{n}', d, n, 'STOP', 'too_late' if late and state == 'IN_FLIGHT' and not stop else 'never_sent'))
                        continue
                    if (d, n) not in self.resending:                   # the SAME reference waits in the normal queue, at the normal speed
                        resend.append((bank, mer, (self._limit(bank, mer, d, deadline, n - 1, tpl), now, n - 1, -1, d, cap)))
                    again.append((now + 600, d, n, k))
                    continue
                if k == 0 and ans[0] == 'PENDING':                     # still unknown: suspect the bank
                    self.health_out.append((bank, sent, 'TECH', 1, mer, n))
                    self.db.execute('UPDATE attempts SET suspect=1 WHERE debit_id=? AND n=?', (d, n))
                if k + 1 < len(after):
                    again.append((max(sent + after[k + 1], now + 60), d, n, k + 1))
                else:
                    self.db.execute("UPDATE attempts SET state='REVIEW', check_at=NULL WHERE debit_id=? AND n=?", (d, n))
                    self.db.execute("UPDATE debits SET state='REVIEW', next_at=NULL WHERE id=? AND state='IN_FLIGHT'", (d,))
                    self._incident(now, d, f'attempt {n}: no final answer after {len(after)} status checks, wait for reconciliation')
                    self.stats['review'] += 1
            for t, d, n, k in again:
                self.db.execute('UPDATE attempts SET checks=?, check_at=? WHERE debit_id=? AND n=?', (k, t, d, n))
        for t, d, n, _ in again:
            heapq.heappush(self.checks, (t, d, n))
        for bank, mer, item in resend:
            self.resending.add((item[4], item[2] + 1))
            self._put(bank, mer, item)
        self.results(final, now)

    # -- sending ----------------------------------------------------------------------------------------------
    def _limit(self, bank, mer, d, deadline, used, tpl):
        """How long this debit may wait for its bank. 0 = not at all: it is outside the pilot."""
        c = self.cfg
        if (c.pilot_banks and bank not in c.pilot_banks) or (c.pilot_merchants and mer not in c.pilot_merchants) \
                or crc32(f'pilot {d}'.encode()) % 1000 >= c.pilot_share * 1000:
            return 0
        return hold_limit(deadline, used, tpl)

    def _queue(self, now):
        while self.future and self.future[0][0] <= now:
            t, d = heapq.heappop(self.future)
            r = self.db.execute('SELECT bank, merchant, deadline, used, cap, probe_seen, template FROM debits '
                                "WHERE id=? AND state='SCHEDULED'", (d,)).fetchone()
            if r:
                bank, mer, deadline, used, cap, seen, tpl = r
                self._put(bank, mer, (self._limit(bank, mer, d, deadline, used, tpl), t, used, seen, d, cap))

    def _put(self, bank, mer, item):
        q = self.ready[bank]
        if not q[mer]:
            self.turn[bank].append(mer)
        heapq.heappush(q[mer], item)
        self.limits[bank][item[0]] += 1
        self.n_ready[bank] += 1

    def _drop(self, bank, item):
        c = self.limits[bank]
        c[item[0]] -= 1
        if c[item[0]] <= 0:
            del c[item[0]]
        self.n_ready[bank] -= 1

    def _take(self, bank, k, limit):
        """Up to k debits whose hold limit is at most `limit`: nearest limit first, merchants in turn within the same limit."""
        q, turn, got = self.ready[bank], self.turn[bank], []
        while turn and len(got) < k:
            h = min(self.limits[bank])
            if h > limit:
                break
            while q[turn[0]][0][0] != h:
                turn.rotate(-1)
            mer = turn.popleft()
            item = heapq.heappop(q[mer])
            got.append(item)
            self._drop(bank, item)
            if q[mer]:
                turn.append(mer)
        return got

    def _take_probe(self, bank, k):
        """Test debits: never one on its last attempt; those not used as a test before come first."""
        q = self.ready[bank]
        able = [(it[3], it[2], crc32(it[4].encode()), mer, it) for mer, h in q.items() for it in h if it[0] and it[2] + 1 < it[5]]
        got = heapq.nsmallest(k, able)
        for _, _, _, mer, it in got:
            q[mer].remove(it)
            heapq.heapify(q[mer])
            if not q[mer]:
                self.turn[bank].remove(mer)
            self._drop(bank, it)
        return [g[4] for g in got]

    def _pick(self, bank, now, room):
        """The attempts this bank may get now: (debits, are they a test batch)."""
        c, rate = self.cfg, self.cfg.bank_rate / self.shards
        fresh = self.guard and -1 <= now - self.snap_at <= c.snapshot_ttl_s
        state, share, pid = self.snap.get(bank, ('CLOSED', 1.0, 0)) if fresh else ('CLOSED', 1.0, 0)
        limit = 1e18
        if state == OPEN and pid and self.probed.get(bank) != pid:
            self.probed[bank] = pid
            size = min(c.probe_size, max(3, self.n_ready[bank] * self.shards // 50))
            return self._take_probe(bank, -(-size // self.shards)), True
        if state in (OPEN, RAMP):
            # Holding a debit past its limit would cost it one of its attempts, so from then on it goes out as normal.
            # Start early enough to send everything with the same or an earlier limit at the normal speed.
            due, ahead = -1.0, 0
            for h in sorted(self.limits[bank]):
                ahead += self.limits[bank][h]
                if h == 0 or now >= back(h, ahead / rate + c.hold_slack_s):
                    due = h
            if due >= 0 or state == OPEN:
                limit, share = due, 1.0
        last, tok = self.tokens.get(bank, (now - 1, 0.0))
        burst = max(1.0, rate * max(2.0, min(30.0, self.gap)))         # two seconds' worth at once, or one slow tick's worth
        tok = min(burst, tok + max(0.0, now - last) * rate * share)
        got = self._take(bank, min(int(tok), room), limit) if limit >= 0 and tok >= 1 else []
        self.tokens[bank] = (now, tok - len(got))
        return got, False

    def send(self, now):
        self._queue(now)
        if in_peak(now, self.cfg.peak_margin_s):
            return 0
        picks = []
        for bank in [b for b, n in self.n_ready.items() if n > 0]:
            room = self.cfg.batch - len(picks)
            if room <= 0:
                break
            got, probe = self._pick(bank, now, room)
            picks += [(it, probe) for it in got]
        if not picks:
            return 0
        out, check = [], now + self.cfg.status_after_s[0]
        oldest = now - self.cfg.late_s                                 # a debit whose deadline is before this is too late
        with self._tx():
            for (_, _, used, seen, d, _), probe in picks:
                n = used + 1
                if seen == -1:                                         # a resend: same attempt, only its time changes
                    self.resending.discard((d, n))
                    r = self.db.execute("SELECT a.sent_at, a.suspect, d.bank, d.merchant FROM attempts a JOIN debits d ON d.id=a.debit_id "
                                        "WHERE d.id=? AND a.n=? AND a.state='PENDING' AND a.resent=0 AND d.state='IN_FLIGHT' AND d.stop=0 "
                                        'AND d.deadline>=?', (d, n, oldest)).fetchone()
                    if r is None:
                        continue                                       # the next status check closes it
                    if r[1]:
                        self.health_out.append((r[2], r[0], 'TECH', -1, r[3], n))
                    self.db.execute('UPDATE attempts SET resent=1, suspect=0, checks=0, sent_at=?, check_at=? WHERE debit_id=? AND n=?', (now, check, d, n))
                    self.stats['resent'] += 1
                    out.append((d, n))
                elif self.db.execute("UPDATE debits SET state='IN_FLIGHT', used=used+1, next_at=NULL, probe_seen=probe_seen+? "
                                     "WHERE id=? AND state='SCHEDULED' AND stop=0 AND used=? AND used<cap AND deadline>=?",
                                     (int(probe), d, used, oldest)).rowcount:
                    self.db.execute("INSERT INTO attempts(debit_id,n,state,sent_at,check_at) VALUES(?,?,'PENDING',?,?)", (d, n, now, check))
                    out.append((d, n))
                elif self.db.execute("UPDATE debits SET state='EXPIRED', next_at=NULL WHERE id=? AND state='SCHEDULED' AND deadline<?",
                                     (d, oldest)).rowcount:
                    self._incident(now, d, 'too late to send')         # we were down for long: a person decides
        for d, n in out:                                               # on disk BEFORE anything is sent
            heapq.heappush(self.checks, (check, d, n))
        if out:
            self.rail.send(out, now)
        self.stats['sent'] += len(out)
        return len(out)

    def tick(self, now, events=()):
        self.gap, self.last_tick = (0.0 if self.last_tick is None else now - self.last_tick), now
        self.results(events, now)
        self.check_status(now)
        return self.send(self.clock() if self.clock else now)          # the calls above may have taken time: look again

    def take_health(self):
        h, self.health_out = self.health_out, []
        return h

    def counts(self):
        return dict(self.db.execute('SELECT state, COUNT(*) FROM debits GROUP BY state').fetchall())

    def people(self):
        """What a person has to look at: kept in the database, so a restart does not hide it."""
        n = self.db.execute('SELECT COUNT(*) FROM incidents').fetchone()[0]
        return dict(count=n, last=self.db.execute('SELECT at, debit_id, what FROM incidents ORDER BY rowid DESC LIMIT 5').fetchall())

    def waiting(self):
        return sum(self.n_ready.values())

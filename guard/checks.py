"""The read-only checks the AI agent can ask for. Code counts; the AI only chooses what to count and reads the result.

Nothing here can pause a bank, release a debit or send anything. Each shard counts its own attempts and the gateway adds the
counts up, so no customer data and no single debit leaves the shard, except the few references that a message needs.
"""
import hashlib

from .policy import DAY, hm, midnight

BY = dict(bank='d.bank', merchant='d.merchant', attempt='a.n', time='CAST(a.sent_at AS INTEGER)/900*900', code="COALESCE(a.code, 'no answer')")
FAILED = "(a.state='TECH' OR a.suspect=1)"                              # suspect: no answer for two minutes


def _where(s):
    sql, args = 'a.sent_at>=? AND a.sent_at<?', [s['t0'], s['t1']]
    for k, col in (('bank', 'd.bank'), ('merchant', 'd.merchant')):
        if s.get(k):
            sql, args = sql + f' AND {col}=?', args + [s[k]]
    if s.get('attempt'):
        sql += ' AND a.n=1' if s['attempt'] == 'first' else ' AND a.n>1'
    return sql, args


def on_shard(db, s):
    """One shard's part. s: {what: count | refs | state | names | newest, t0, t1, by, bank, merchant, attempt, ids}."""
    if s['what'] == 'state':
        return [r for d, n in s['ids'] for r in db.execute(
            'SELECT a.debit_id, a.n, a.state, a.code, a.sent_at FROM attempts a WHERE a.debit_id=? AND a.n=?', (d, n))]
    where, args = _where(s)
    if s['what'] == 'names':
        return db.execute(f'SELECT DISTINCT d.merchant, d.bank FROM attempts a JOIN debits d ON d.id=a.debit_id WHERE {where}', args).fetchall()
    if s['what'] == 'newest':
        return db.execute(f"SELECT a.sent_at, {FAILED} FROM attempts a JOIN debits d ON d.id=a.debit_id WHERE {where} AND (a.state IN ('TECH','SUCCESS','BUSINESS') "
                          f'OR a.suspect=1) ORDER BY a.sent_at DESC LIMIT 30', args).fetchall()
    if s['what'] == 'refs':
        return db.execute(f'SELECT a.debit_id, a.n, d.merchant, a.sent_at, a.code FROM attempts a JOIN debits d ON d.id=a.debit_id '
                          f'WHERE {where} AND {FAILED} ORDER BY a.sent_at DESC LIMIT 5', args).fetchall()
    extra = f' AND {FAILED}' if s['by'] == 'code' else ''
    return db.execute(f"SELECT {BY[s['by']]}, SUM({FAILED}), SUM(a.state IN ('TECH','SUCCESS','BUSINESS') OR a.suspect=1), "
                      f"SUM(a.state IN ('PENDING','REVIEW') AND a.suspect=0) FROM attempts a JOIN debits d ON d.id=a.debit_id "
                      f'WHERE {where}{extra} GROUP BY 1', args).fetchall()


def add_up(parts):
    out = {}
    for part in parts:
        for g, *v in part:
            out[g] = [a + b for a, b in zip(out.get(g, [0, 0, 0]), v)]
    return out


def verdict(failed, n):
    """Is it working? Decided by code, so a few attempts are never turned into a claim."""
    limit = .20 if n < 20 else .10 if n < 100 else .05                  # everyday technical failures are about 1%
    if failed >= 3 and failed / n > limit:
        return 'STILL FAILING'
    return 'WORKING' if n >= 10 and failed <= 1 + .03 * n else 'NOT ENOUGH DATA'      # between the two: not clear yet


def bank_ref(debit, n):
    """A made-up 12-digit reference, standing in for the one the bank knows the payment by."""
    return str(6 * 10 ** 11 + int(hashlib.sha256(f'{debit}/{n}'.encode()).hexdigest(), 16) % 10 ** 11)


def clock_time(text, now):
    """'14:10' -> the latest such moment that is not in the future."""
    h, m = str(text).strip().split(':')
    if not (0 <= int(h) < 24 and 0 <= int(m) < 60):
        raise ValueError('time must be HH:MM')
    t = midnight(now) + int(h) * 3600 + int(m) * 60
    return t if t <= now else t - DAY


class Checks:
    """source: object with ask(spec) -> one list per shard, and log(bank) -> guard log entries."""
    def __init__(self, source):
        self.src = source

    def _count(self, by, t0, t1, bank=None, merchant=None, attempt=None):
        return add_up(self.src.ask(dict(what='count', by=by, t0=t0, t1=t1, bank=bank, merchant=merchant, attempt=attempt)))

    def since(self, t0, t1, bank, merchant=None, attempt=None):
        f, n, wait = [sum(v[i] for v in self._count('bank', t0, t1, bank, merchant, attempt).values()) for i in range(3)]
        return dict(result=f'{f} of {n} attempts sent since {hm(t0)} failed', no_answer_yet=wait, verdict=verdict(f, n))

    def newest(self, t0, t1, bank, merchant=None, attempt=None):
        """How the newest 30 answered attempts went: what is true now, also after a quiet hour."""
        rows = sorted((r for p in self.src.ask(dict(what='newest', t0=t0, t1=t1, bank=bank, merchant=merchant, attempt=attempt)) for r in p), reverse=True)[:30]
        f = sum(r[1] for r in rows)
        return dict(result=f'{f} of the newest {len(rows)} attempts failed', verdict=verdict(f, len(rows)))

    def broken_groups(self, t0, t1, bank):
        """Merchants, or first attempts / retries, that clearly still fail inside a bank that looks fine as a whole."""
        return [f'{by} {g}: {f} of {n} failed' for by in ('merchant', 'attempt') for g, (f, n, _) in self._count(by, t0, t1, bank).items() if verdict(f, n) == 'STILL FAILING']

    def names(self, t0, t1):
        rows = [r for p in self.src.ask(dict(what='names', t0=t0, t1=t1)) for r in p]
        return {r[0] for r in rows}, {r[1] for r in rows}

    def run(self, c, bank, start, now, refs):
        """One check as the AI asked for it. start: when this case's window begins. refs: references already given out in this case."""
        tool, t0, t1 = c['tool'], clock_time(c['from'], now) if c.get('from') else start, clock_time(c['to'], now) if c.get('to') else now
        who = dict(merchant=c.get('merchant') or None, attempt=c.get('attempt') or None)
        if who['attempt'] not in (None, 'first', 'retries'):
            raise ValueError("attempt must be 'first' or 'retries'")
        if t0 >= t1:
            raise ValueError('the start time is not before the end time')
        if tool == 'since':
            if not c.get('from'):
                raise ValueError("'since' needs a 'from' time")
            return self.since(t0, now, bank, **who)
        if tool == 'compare':
            by = c.get('by')
            if by not in BY:
                raise ValueError('compare needs by = ' + ' | '.join(BY))
            got = self._count(by, t0, t1, None if by == 'bank' else bank, **who)
            word = lambda f, n: f'{f} of {n} failed'
            out = dict(window=f'{hm(t0)} to {hm(t1)}')
            if by == 'bank':                                            # 50 banks: show ours, the rest together, and any other bad one
                rest = [v for b, v in got.items() if b != bank]
                f, n, _ = got.get(bank, [0, 0, 0])
                out['groups'] = {bank: word(f, n), 'all other banks together': word(sum(v[0] for v in rest), sum(v[1] for v in rest))}
                bad = sorted((b for b, v in got.items() if b != bank and v[0] >= 3 and v[0] / v[1] >= .2), key=lambda b: -got[b][0])
                out['other_banks_failing_too'] = f'{len(bad)} banks' + (': ' + ', '.join(bad[:5]) if bad else '')
            elif by == 'code':
                out['groups'] = {g: f'{v[0]} times' for g, v in got.items()}
            else:
                name = dict(merchant='merchant {}', attempt='attempt number {}', time='15 minutes from {}')[by]
                out['groups'] = {name.format(hm(g) if by == 'time' else g): word(*v[:2]) for g, v in sorted(got.items())}
            return out
        if tool == 'references':
            rows = sorted((r for p in self.src.ask(dict(what='refs', t0=t0, t1=t1, bank=bank, **who)) for r in p), key=lambda r: -r[3])[:5]
            for d, n, mer, *_ in rows:
                refs[bank_ref(d, n)] = [d, n, mer]
            return dict(failed_attempts=[dict(bank_reference=bank_ref(d, n), debit=d, attempt_number=n, sent=hm(t), code=code or 'no answer') for d, n, _, t, code in rows])
        if tool == 'lookup':
            want = [str(r) for r in c.get('references') or []][:10]
            rows = [r for p in self.src.ask(dict(what='state', ids=[refs[r][:2] for r in want if r in refs])) for r in p]
            say = dict(SUCCESS='paid', TECH='failed technically', BUSINESS='the bank answered: not enough money', PENDING='no answer yet', REVIEW='no final answer')
            return dict(our_records={bank_ref(d, n): f'{say.get(st, st)}, sent {hm(t)}' for d, n, st, _, t in rows},
                        not_from_this_case=[r for r in want if r not in refs])
        if tool == 'guard_log':
            return dict(log=[f"{e['time']} {e['state']}: {e['why']}" for e in self.src.log(bank)[-8:]])
        raise ValueError('unknown check')

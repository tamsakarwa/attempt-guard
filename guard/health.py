"""Bank health: one circuit breaker per customer bank, fed by all merchants' results.

The evidence can be AutoPay results or any other traffic the gateway sees at that bank, such as ordinary UPI payments. With
that extra signal a pause can end without spending AutoPay attempts as tests.

It holds only counters, so it can be lost and rebuilt; it never sees a debit or a customer.
Kinds of evidence:
  TECH  the customer's bank failed technically, or the status is still unknown (suspected)
  UP    the bank answered: a success, or the bank's own business decline (low balance means the bank is UP)
Anything else (revoked mandate, merchant or gateway error) says nothing about the bank and is not reported here.
"""
from collections import defaultdict
from dataclasses import dataclass, field

from .policy import Config, back, hm, in_peak

CLOSED, OPEN, RAMP, WATCH = 'CLOSED', 'OPEN', 'RAMP', 'WATCH'          # WATCH is only a log entry: a person (or the AI) looks


@dataclass
class Breaker:
    state: str = CLOSED
    since: float = 0.0                          # only results of attempts SENT after this count
    epoch: int = 0
    probe_id: int = 0
    next_probe: float = 0.0
    watched: dict = field(default_factory=dict)  # reason -> last alert
    next_watch: float = 0.0
    doubt_since: float | None = None
    groups: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(lambda: [0, 0])))  # merchant / attempt no. -> counts
    probes: int = 0                             # probes since the pause
    counts: dict = field(default_factory=lambda: defaultdict(lambda: [0, 0]))     # send second -> [tech, up]


class BankHealth:
    def __init__(self, cfg=Config()):
        self.cfg, self.b, self.log = cfg, defaultdict(Breaker), []

    def report(self, rows):
        """rows: (bank, sent_at, kind, n[, merchant, attempt number]). Counted by SEND time, so late answers cannot reopen or re-pause a bank.
        n = -1 takes back a suspected failure once the real answer is known."""
        for bank, sent, kind, n, *who in rows:
            k = 0 if kind == 'TECH' else 1
            self.b[bank].counts[int(sent)][k] += n
            for g in who and (('merchant', who[0]), ('attempts', 'first' if who[1] == 1 else 'retries')):
                self.b[bank].groups[g][int(sent)][k] += n

    def _one_group(self, br, since, now):
        """The one merchant (or 'only retries') that explains the failures while everybody else is fine, or None.

        'Everybody else' is counted only over the time of this group's latest failures. Good answers from before an outage
        must not hide it. If nobody else tried in that time, wait up to a minute for a clearer picture."""
        doubt = False
        for g, c in br.groups.items():
            t, m = self._tally(br, since, c)
            if t < self.cfg.small_min or t / m < self.cfg.open_share:
                continue
            tech, n = self._tally(br, since)
            others_fine = n - m >= self.cfg.small_min and (tech - t) / (n - m) < self.cfg.one_group_rest
            need, start = min(self.cfg.open_min, max(self.cfg.small_min, t * 3 // 4)), since
            for s in sorted((s for s in c if s >= since and c[s][0] > 0), reverse=True):
                need -= c[s][0]
                start = s
                if need <= 0:
                    break
            t, m = self._tally(br, start, c)
            tech, n = self._tally(br, start)
            if m and t / m >= self.cfg.open_share and n - m >= self.cfg.small_min and (tech - t) / (n - m) < self.cfg.one_group_rest:
                return f'only {g[0]} {g[1]}', f'{t} of {m} failed, all others {tech - t} of {n - m}'
            doubt |= others_fine and n - m < self.cfg.small_min
        if not doubt:
            br.doubt_since = None
        elif br.doubt_since is None:
            br.doubt_since = now
        return ('', '') if doubt and now < br.doubt_since + self.cfg.doubt_s else None

    def _watch(self, bank, br, now, start, tech, n):
        """Alerts for a person (and the AI): something fails, but pausing the bank would be wrong. Once an hour per reason."""
        one = self._one_group(br, start, now)
        if one and one[0] or not one and n >= self.cfg.watch_min and tech / n >= self.cfg.watch_share:
            why, text = one or ('part of the attempts', f'{tech} of {n} failed technically')
            if now >= br.watched.get(why, -1e18) + 3600:
                br.watched[why] = now
                self.log.append(dict(at=now, time=hm(now), bank=bank, state=WATCH, why=f'not paused. {why}: {text}'))

    def _tally(self, br, since, counts=None):
        tech = up = 0
        for s, (a, b) in (br.counts if counts is None else counts).items():
            if s >= since:
                tech, up = tech + max(0, a), up + b
        return tech, tech + up

    def _move(self, bank, br, state, now, why):
        br.state, br.since = state, now
        br.epoch += 1
        self.log.append(dict(at=now, time=hm(now), bank=bank, state=state, why=why))

    def update(self, now):
        c = self.cfg
        for bank, br in self.b.items():
            for s in [s for s in br.counts if s < now - 4 * c.window_s]:
                del br.counts[s]
                for g in list(br.groups):
                    br.groups[g].pop(s, None)
                    if not br.groups[g]:
                        del br.groups[g]
            if br.state == CLOSED:
                start = max(int(br.since), now - c.window_s)
                tech, n = self._tally(br, start)
                if n < c.open_min:                                  # small bank: fewer answers, but nearly all must fail
                    start = max(int(br.since), now - c.small_window_s)
                    tech, n = self._tally(br, start)
                    bad = n >= c.small_min and tech / n >= c.small_share
                else:
                    bad = tech / n >= c.open_share
                bad = bad and any(v[0] > 0 for x, v in br.counts.items() if x >= now - c.fresh_s)      # never pause on old news
                if bad and not self._one_group(br, start, now):
                    self._pause(bank, br, now, f'{tech} of {n} attempts failed technically')
                elif now >= br.next_watch:
                    br.next_watch = now + 30
                    self._watch(bank, br, now, start, tech, n)
            elif br.state == OPEN:
                tech, n = self._tally(br, int(br.since))
                if n >= c.close_min and tech / n <= c.close_share and now >= br.since + c.close_wait_s:
                    self._move(bank, br, RAMP, now, f'test batch: bank answered {n - tech} of {n}')
                elif now >= br.next_probe and not in_peak(now, c.peak_margin_s):
                    br.probe_id = max(br.probe_id + 1, int(now))    # never repeats, even if this process restarted
                    br.next_probe = now + c.probe_every_s * c.probe_backoff[min(br.probes, len(c.probe_backoff) - 1)]
                    br.probes += 1
                    br.since = now                                  # judge this probe on its own answers only
            else:
                tech, n = self._tally(br, int(br.since))
                done = now >= br.since + c.ramp_step_s * len(c.ramp)
                bad = n >= (c.small_min if done else c.ramp_min) and tech / n >= c.ramp_share
                if bad and not self._one_group(br, int(br.since), now):
                    self._pause(bank, br, now, f'failed again: {tech} of {n}')
                elif done and n and (bad or tech / n < c.ramp_share):
                    self._move(bank, br, CLOSED, now, 'normal speed')

    def _pause(self, bank, br, now, why):
        self._move(bank, br, OPEN, now, why)
        br.next_probe, br.probes = now + self.cfg.probe_every_s, 0

    def save(self):
        """Which banks are paused, in a form that fits in a file. Counts are not kept: they refill in minutes."""
        return {bank: [b.state, b.since, b.epoch, b.probe_id, b.next_probe, b.probes] for bank, b in self.b.items() if b.state != CLOSED}

    def restore(self, saved, now, max_age_s=7200):
        for bank, (state, since, epoch, probe_id, next_probe, probes) in saved.items():
            last = max(since, next_probe - self.cfg.probe_every_s * max(self.cfg.probe_backoff))
            if back(now, max_age_s) <= last <= now:                    # peak hours do not count: nothing is tested then
                self.b[bank] = Breaker(state, since, epoch, probe_id, next_probe, probes)
                self.log.append(dict(at=now, time=hm(now), bank=bank, state=state, why='remembered after a restart'))

    def snapshot(self, now):
        """What the senders need: {bank: (state, speed share, probe id)}. Healthy banks are left out."""
        out = {}
        for bank, br in self.b.items():
            if br.state == OPEN:
                out[bank] = (OPEN, 0.0, br.probe_id)
            elif br.state == RAMP:
                step = min(len(self.cfg.ramp) - 1, int((now - br.since) / self.cfg.ramp_step_s))
                out[bank] = (RAMP, self.cfg.ramp[step], br.probe_id)
        return out

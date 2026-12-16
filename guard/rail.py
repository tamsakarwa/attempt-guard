"""A stand-in for the bank side, with its own books. It is the independent witness in every test.

It decides each result from a hash of (seed, debit, attempt), so two policies meet the same customers and the same luck.
Approval and everyday failure rates per bank are NPCI's AutoPay figures for October 2026 (per attempt, top 50 banks).
"""
import heapq
import random
from collections import defaultdict
from zlib import crc32

from .policy import in_peak

# bank: (attempts in million, approved %, technical decline %)
NPCI = {'SBI': (631.86, 27.03, 1.03), 'Bank of Baroda': (209.50, 20.64, .63), 'Union Bank': (169.73, 22.91, .64),
        'PNB': (157.77, 22.18, .48), 'India Post PB': (152.23, 8.05, .67), 'Kotak': (145.03, 20.49, .07),
        'HDFC': (137.76, 35.65, .01), 'Canara': (117.23, 26.17, 1.23), 'Airtel PB': (115.24, 8.19, .28),
        'Indian Bank': (98.38, 18.35, .26)}
REST = (19.0, 22.42, .68)                        # each of the other 40 banks: equal size, overall average rates
BANKS = {**NPCI, **{f'Bank {i:02d}': REST for i in range(11, 51)}}


def u(*key):
    """Uniform 0-1 from a key: the same for every policy."""
    return (crc32('|'.join(map(str, key)).encode()) * 2654435761 % 2 ** 32) / 2 ** 32


class Rail:
    def __init__(self, outages=None, seed=7, mode='decline', share=1.0, lose=.005, dup=.01, latency=(1, 4), td=None, only=None):
        """outages: {bank: [(start, end)]}. mode during an outage: 'decline' (fast error) or 'timeout' (no answer).
        only: the fault hits one group, {'merchant': 'M3'} or {'from_attempt': 2}; used to test the AI write-up.
        lose: share of normal answers that never arrive (only a status check finds them). dup: share sent twice."""
        self.out, self.seed, self.mode, self.share = outages or {}, seed, mode, share
        self.only, self.merchant_of = only or {}, {}
        self.lose, self.dup, self.latency, self.td = lose, dup, latency, td
        self.book, self.box, self.paid = {}, [], defaultdict(int)
        self.arrivals, self.peak_hits, self.overlaps, self.seq = defaultdict(int), 0, 0, 0
        self.open_until = {}
        self.bank_of = {}

    def down(self, bank, t):
        return any(a <= t < b for a, b in self.out.get(bank, ()))

    def _in_group(self, d, n):
        return n >= self.only.get('from_attempt', 1) and self.only.get('merchant') in (None, self.merchant_of.get(d))

    def send(self, refs, now):
        for d, n in refs:
            if (d, n) in self.book:                                     # the same reference twice is one attempt
                continue
            bank = self.bank_of[d]
            self.peak_hits += in_peak(now)
            self.overlaps += self.open_until.get(d, 0) > now            # an earlier attempt is still undecided
            _, ok, td = BANKS.get(bank, REST)
            td = td if self.td is None else self.td
            x, hit = u(self.seed, d, n, 'r') * 100, self.down(bank, now) and u(self.seed, d, n, 's') < self.share and self._in_group(d, n)
            answer_at = now + self.latency[0] + u(self.seed, d, n, 'l') * (self.latency[1] - self.latency[0])
            silent = u(self.seed, d, n, 'x') < self.lose
            if hit:
                res = ('TECH', 'bank_down')
                if self.mode == 'timeout':
                    silent, answer_at = True, next(b for a, b in self.out[bank] if a <= now < b) + 60
            elif x < td:
                res = ('TECH', 'bank_technical_error')
            elif x < td + ok:
                res = ('SUCCESS', 'ok')
            else:
                res = ('BUSINESS', 'insufficient_funds')
            self.book[(d, n)] = (now, answer_at, *res, hit)
            self.arrivals[d] += 1
            self.open_until[d] = answer_at
            self.paid[d] += res[0] == 'SUCCESS'
            if not silent:
                for _ in range(2 if u(self.seed, d, n, 'd') < self.dup else 1):
                    self.seq += 1
                    heapq.heappush(self.box, (answer_at + 5 * (_ > 0), self.seq, (f'{d}:{n}', d, n, *res)))

    def events(self, now):
        out = []
        while self.box and self.box[0][0] <= now:
            out.append(heapq.heappop(self.box)[2])
        return out

    def status(self, refs, now):
        out = []
        for r in refs:
            b = self.book.get(tuple(r))
            out.append(('NOT_FOUND', '') if b is None else (b[2], b[3]) if b[1] <= now else ('PENDING', ''))
        return out

    def violations(self, caps):
        """Checked from the bank's own books, not from the service's database."""
        return dict(double_debits=sum(v > 1 for v in self.paid.values()), in_peak=self.peak_hits,
                    over_cap=sum(v > caps.get(d, 4) for d, v in self.arrivals.items()), overlapping=self.overlaps,
                    after_success=sum(self.book[(d, n)][2] == 'SUCCESS' and (d, n + 1) in self.book for d, n in self.book))


def make_debits(n, day0, batch=('05:00', '07:00'), template='hourly', merchants=5, seed=7, rail=None):
    from .policy import at
    rng = random.Random(seed)
    names = list(BANKS)
    banks = rng.choices(names, [BANKS[b][0] for b in names], k=n)
    lo, hi = at(day0, batch[0]), at(day0, batch[1])
    rows = [(f'd{i:07d}', f'M{i % merchants + 1}', b, rng.randrange(9_900, 150_000), template, rng.uniform(lo, hi))
            for i, b in enumerate(banks)]
    if rail is not None:
        rail.bank_of.update((r[0], r[2]) for r in rows)
        rail.merchant_of.update((r[0], r[1]) for r in rows)
    return rows

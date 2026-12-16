"""Runs the REAL service code (shard + bank health + database) through a simulated day, with and without the guard.

    python -m guard.sim            writes docs/guard_results.csv

Only the clock and the bank are simulated. Each scenario compares the same debits, the same customers and the same outage
under four policies. 'Reached' means at least one attempt was answered by a working bank before the deadline (end of the due
day). It does not mean the customer paid. 'Worse off' is counted debit by debit against the same retry template without the
guard.
"""
import argparse
import csv
import random
import statistics as st
from multiprocessing import Pool

from .health import BankHealth
from .policy import DAY, TEMPLATES, Config, at
from .rail import BANKS, Rail, make_debits
from .shard import Shard

DAY0 = 1_797_359_400 - 1_797_359_400 % DAY - 19_800 + DAY      # an IST midnight
POLICIES = [('hourly', False), ('hourly', True), ('3-hourly', False), ('3-hourly', True)]


def day(outages, template, guard, n=50_000, cfg=Config(), seed=7, step=5, batch=('05:00', '07:00'), other_traffic=False, **rail_kw):
    """One simulated day. outages: {bank: [(hh:mm, hours)]}."""
    spans = {b: [(at(DAY0, s), at(DAY0, s) + h * 3600) for s, h in v] for b, v in outages.items()}
    rail = Rail(spans, seed=seed, **rail_kw)
    shard, health = Shard(':memory:', rail, cfg, guard=guard, durable=False), BankHealth(cfg)
    rows = make_debits(n, DAY0, batch, template, seed=seed, rail=rail)
    shard.add(rows)
    t, end = min(r[5] for r in rows) // step * step, DAY0 + DAY * cfg.hold_days
    max_wait = 0
    while t < end:
        if guard:
            if other_traffic and int(t) % 60 < step:               # the gateway's ordinary UPI payments at each bank
                health.report([(b, t, 'TECH' if rail.down(b, t) else 'UP', 20) for b in spans])
            health.report(shard.take_health())
            health.update(t)
            shard.set_health(health.snapshot(t), t)
        shard.tick(t, rail.events(t))
        max_wait = max(max_wait, shard.waiting())
        if not shard.future and not shard.waiting() and not shard.checks:
            break
        t += step
    caps = {r[0]: len(TEMPLATES[template]) + 1 for r in rows}
    per = {}
    for (d, k), (sent, _, res, code, hit) in rail.book.items():
        p = per.setdefault(d, [0, 0, None, False])                  # healthy answers, spent on a down bank, first reach, paid
        if hit:
            p[1] += 1
        elif res != 'TECH' and sent < end:
            p[0] += 1
            p[2] = min(p[2] or sent, sent)
            p[3] |= res == 'SUCCESS'
    return dict(per=per, viol=rail.violations(caps), log=health.log, rows=rows, spans=spans, shard=shard, max_wait=max_wait,
                unsent=sum(r[0] not in per for r in rows))


def compare(name, outages, seeds=(7,), **kw):
    """All four policies on the same day. Returns result rows."""
    out = []
    agg = {p: [] for p in POLICIES}
    for s in seeds:
        base = {}
        for tpl, g in POLICIES:
            r = day(outages, tpl, g, seed=s, **kw)
            hit = [x[0] for x in r['rows'] if x[2] in outages]
            per = r['per']
            z = [0, 0, None, False]
            reach = {d: per.get(d, z) for d in hit}
            if not g:
                base[tpl] = reach
            b = base[tpl]
            waits = [(reach[d][2] - x) / 3600 for d, x in ((q[0], q[5]) for q in r['rows'] if q[2] in outages) if reach[d][2]]
            agg[(tpl, g)].append(dict(
                debits=len(hit), not_reached=sum(v[0] == 0 for v in reach.values()), wasted=sum(v[1] for v in reach.values()),
                # unpaid debits that met a working bank fewer times than they would have without the guard
                worse_off=sum((b[d][0] > 0 and v[0] == 0) or (b[d][0] > v[0] and not v[3]) for d, v in reach.items()),
                worse_never=sum(b[d][0] > 0 and v[0] == 0 for d, v in reach.items()),
                better_off=sum((v[0] > b[d][0] and not b[d][3]) for d, v in reach.items()),
                hours=st.median(waits) if waits else None, pauses=sum(e['state'] == 'OPEN' for e in r['log']),
                violations=sum(r['viol'].values())))
    for (tpl, g), rs in agg.items():
        row = dict(scenario=name, policy=tpl + (' + guard' if g else ''), days=len(rs))
        for k in rs[0]:
            vals = [x[k] for x in rs if x[k] is not None]
            row[k] = round(sum(vals) / (len(vals) if k == 'hours' else 1), 2) if vals else ''
        out.append(row)
        print('  '.join(f'{k}={v}' for k, v in row.items()), flush=True)
    return out


def _job(name, outages, kw):
    return compare(name, outages, **kw)


def all_scenarios(quick=False, workers=6):
    n = 5_000 if quick else 50_000
    jobs = []

    def add(name, outages, **kw):
        jobs.append((name, outages, kw))

    for h in (1, 2, 4, 8, 12):
        add(f'SBI down {h}h from 05:00', {'SBI': [('05:00', h)]}, n=n)
    add('SBI down 4h from 06:00 (mid-batch)', {'SBI': [('06:00', 4)]}, n=n)
    add('SBI down 4h, no answers at all (timeouts)', {'SBI': [('05:00', 4)]}, n=n, mode='timeout')
    add('SBI 40% failing for 4h', {'SBI': [('05:00', 4)]}, n=n, share=.4)
    add('SBI 60% failing for 4h', {'SBI': [('05:00', 4)]}, n=n, share=.6)
    add('SBI up and down: 1h down, 30 min up, 4 times', {'SBI': [('05:00', 1), ('06:30', 1), ('08:00', 1), ('09:30', 1)]}, n=n)
    add('5 large banks down 4h together', {b: [('05:00', 4)] for b in ('SBI', 'PNB', 'Canara', 'Indian Bank', 'Bank of Baroda')}, n=n)
    add('10 small banks down 4h together', {f'Bank {i}': [('05:00', 4)] for i in range(11, 21)}, n=n)
    add('Very small bank down 12h (about 70 debits)', {'Bank 11': [('05:00', 12)]}, n=8_000 if not quick else n)
    add('SBI down 4h, other UPI traffic as signal', {'SBI': [('05:00', 4)]}, n=n, other_traffic=True)
    add('SBI down 12h, deadline next day (merchant choice)', {'SBI': [('05:00', 12)]}, n=n, cfg=Config(hold_days=2))
    add('SBI down 4h, 500,000 debits, same 5/s limit', {'SBI': [('05:00', 4)]}, n=50_000 if quick else 500_000)
    add('No outage, 10% everyday failures, 10 days (false pauses?)', {'SBI': []}, n=n, td=10, seeds=tuple(range(10, 20)))
    add('No outage, normal failures, 10 days', {'SBI': []}, n=n, seeds=tuple(range(10, 20)))
    rng = random.Random(1)                                          # outage start and length drawn at random, not chosen by us
    for i in range(4 if quick else 20):
        bank = rng.choices(list(BANKS), [v[0] for v in BANKS.values()])[0]
        m, h = rng.randrange(0, 16 * 60), round(rng.uniform(.5, 8), 1)
        start = f'{m // 60:02d}:{m % 60:02d}'
        add(f'random {i + 1:02d}: {bank} from {start} for {h}h', {bank: [(start, h)]}, n=n, seeds=(100 + i,))
    with Pool(workers) as pool:
        done = pool.starmap(_job, jobs, chunksize=1)
    return [row for rows in done for row in rows]


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--quick', action='store_true')
    ap.add_argument('--out', default='docs/guard_results.csv')
    a = ap.parse_args()
    S = all_scenarios(a.quick)
    with open(a.out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, S[0].keys())
        w.writeheader()
        w.writerows(S)

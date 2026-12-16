"""How much can this computer handle? Real processes, real disk commits, results returning 1-4 seconds later.

    python -m guard.loadtest --shards 1 2 4 --rates 500 1000 2000 4000 --seconds 180

Open loop: debits fall due at a fixed rate whether or not the service keeps up. Delay = time the bank received the attempt
minus time it was due, taken from the bank's books. 'Kept up' = delay did not grow and 99% arrived within 2 seconds.
The per-bank speed limit is lifted here, because the test asks what our software can do, not what a bank accepts.
"""
import argparse
import csv
import os
import platform
import tempfile
import time

import psutil

from .gateway import Service
from .rail import make_debits
from .sim import DAY0

START = DAY0 + 1800                                                      # 00:30, outside the peak windows


def pct(v, p):
    return v[min(len(v) - 1, int(len(v) * p))]


def one(shards, rate, seconds, port=8600):
    folder = tempfile.mkdtemp(prefix='guard_load_')
    n = int(rate * seconds)
    lead = 15 + n / 4000                                                 # time to load everything before the first one is due
    s = Service(folder, shards, port, 1.0, START, dict(bank_rate=1e9))
    try:
        rows = make_debits(n, DAY0, ('00:00', '00:01'))
        t = s.clock.now()
        first = t + lead
        rows = [(*r[:5], first + i / rate) for i, r in enumerate(rows)]
        for i in range(0, n, 2000):
            s.add(rows[i:i + 2000])
        intake = n / (s.clock.now() - t)
        late = s.clock.now() - first
        if late > 0:
            print(f'loading took {late:.0f}s too long: the first debits were already due', flush=True)
        time.sleep(max(0, first - s.clock.now()))
        procs = {k: psutil.Process(p.pid) for k, p in s.procs.items()}
        # a venv python on Windows is a small launcher: measure the child that does the work
        procs = {k: (p.children() or [p])[0] for k, p in procs.items()}
        for p in procs.values():
            p.cpu_percent()
        time.sleep(seconds)
        cpu = {k: round(p.cpu_percent()) for k, p in procs.items()}
        end = s.clock.now()
        while s.clock.now() < end + 60:                                  # let it drain, at most a minute
            if s.call(2, '/view')['attempts'] >= n:
                break
            time.sleep(.5)
        drained = s.clock.now()
        time.sleep(6 if seconds < 120 else 135)                         # late answers are found by the 120 s status check
        stats = [x['stats'] for x in s.view(False)['shards']]
        led = os.path.join(folder, 'books.csv')
        s.call(2, '/ledger', led)
        viol = sum(s.call(2, '/view')['violations'].values())
    finally:
        s.close()
    due = {r[0]: r[5] for r in rows}
    got = {}
    for line in open(led, encoding='utf-8'):
        d, k, at = line.split(',')[:3]
        if k == '1':
            got[d] = float(at)
    delay = [(due[d], max(0.0, at - due[d])) for d, at in got.items()]
    d1 = sorted(x for t, x in delay if t < first + seconds / 2)
    d2 = sorted(x for t, x in delay if t >= first + seconds / 2)
    al = sorted(x for _, x in delay)
    results = sum(x.get(k, 0) for x in stats for k in ('SUCCESS', 'BUSINESS', 'TECH'))
    kept = len(got) == n and results >= n * .999 and pct(al, .99) <= 2 and pct(d2, .5) <= pct(d1, .5) + .5
    size = sum(os.path.getsize(os.path.join(folder, f)) for f in os.listdir(folder) if f.startswith('shard')) / 1e6
    row = dict(shards=shards, offered_per_s=rate, seconds=seconds, attempts=n, reached_bank=len(got),
               achieved_per_s=round(len(got) / max(seconds, drained - first), 0), results_recorded=results, intake_per_s=round(intake),
               delay_p50_ms=round(pct(al, .5) * 1000), delay_p99_ms=round(pct(al, .99) * 1000), delay_max_ms=round(al[-1] * 1000),
               kept_up='yes' if kept else 'no', rule_breaks=viol, cpu_busiest_worker=max(v for k, v in cpu.items() if 'worker' in k),
               cpu_bank=cpu['bank'], cpu_health=cpu['health'], disk_mb=round(size))
    print('  '.join(f'{k}={v}' for k, v in row.items()), flush=True)
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--shards', type=int, nargs='+', default=[1, 2, 4])
    ap.add_argument('--rates', type=int, nargs='+', default=[500, 1000, 2000, 4000])
    ap.add_argument('--seconds', type=int, default=180)
    ap.add_argument('--repeat', type=int, default=1)
    ap.add_argument('--out', default='docs/load_results.csv')
    a = ap.parse_args()
    print(platform.processor(), '|', psutil.cpu_count(), 'logical CPUs |', round(psutil.virtual_memory().total / 2 ** 30), 'GB RAM', flush=True)
    out = [one(k, r, a.seconds) for k in a.shards for r in a.rates for _ in range(a.repeat)]
    with open(a.out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, out[0].keys())
        w.writeheader()
        w.writerows(out)


if __name__ == '__main__':
    main()

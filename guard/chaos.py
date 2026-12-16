"""Crash test on the real, separate processes: hard-kills workers and the health process while banks go up and down.

    python -m guard.chaos --debits 5000 --kills 40

The verdict comes from the mock bank's books, compared with the service's databases afterwards.
"""
import argparse
import os
import random
import sqlite3
import tempfile
import threading
import time

from .gateway import Service
from .rail import make_debits
from .sim import DAY0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--debits', type=int, default=5000)
    ap.add_argument('--kills', type=int, default=40)
    ap.add_argument('--speed', type=float, default=60)
    ap.add_argument('--seed', type=int, default=1)
    a = ap.parse_args()
    rng, folder = random.Random(a.seed), tempfile.mkdtemp(prefix='guard_chaos_')
    s = Service(folder, 2, 8500, a.speed, DAY0 + 3600 - 60, lose=.02, dup=.05, seed=a.seed)
    rows = make_debits(a.debits, DAY0, ('01:10', '04:30'), seed=a.seed)
    parts = [rows[i:i + 100] for i in range(0, len(rows), 100)]

    def give(batch):
        for _ in range(2):                                             # every batch twice, and again while a worker is down
            while True:
                try:
                    s.add(batch)
                    break
                except OSError:
                    time.sleep(.2)
    for b in parts[::2]:
        give(b)
    later = threading.Thread(target=lambda: [(give(b), time.sleep(.3)) for b in parts[1::2]])      # the rest arrives during the kills
    later.start()
    kills, t_end = {}, DAY0 + 9.4 * 3600
    gap = (t_end - s.clock.now()) / a.speed / (a.kills + 1)
    for k in range(a.kills):
        time.sleep(gap * rng.uniform(.5, 1.5))
        if k % 5 == 0:
            s.call(2, '/outage', dict(banks=['SBI', 'PNB'], hours=rng.choice([.3, .7, 1.5]), mode=rng.choice(['decline', 'timeout'])))
        name = rng.choice(['worker 0', 'worker 1', 'worker 0', 'worker 1', 'health'])
        s.kill(name)
        kills[name] = kills.get(name, 0) + 1
    later.join()
    s.call(2, '/outage', dict(banks=['SBI', 'PNB'], hours=0))
    while s.clock.now() < t_end:                                       # let everything finish before the 10:00 peak
        time.sleep(1)
    time.sleep(2)
    book, led = s.call(2, '/view'), os.path.join(folder, 'bank_books.csv')
    s.call(2, '/ledger', led)
    s.close()
    seen, paid = {}, set()
    for line in open(led, encoding='utf-8'):
        d, n, at, res, _ = line.strip().split(',')
        seen.setdefault(d, set()).add(int(n))
        if res == 'SUCCESS':
            paid.add(d)
    states = {}
    for i in range(2):
        db = sqlite3.connect(os.path.join(folder, f'shard{i}.db'))
        states.update(db.execute('SELECT id, state FROM debits').fetchall())
        db.close()
    count = {}
    for v in states.values():
        count[v] = count.get(v, 0) + 1
    print(f"kills: {kills}   attempts at the bank: {book['attempts']:,}")
    print(f"bank's books, rule breaks: {book['violations']}")
    print(f'debits given: {len(rows):,}   in our databases: {len(states):,}   never sent: {sum(r[0] not in seen for r in rows)}')
    print(f'our final states: {count}')
    ours = {d for d, v in states.items() if v == 'SUCCEEDED'}
    print(f"paid at the bank but not marked paid: {len(paid - ours)}   marked paid but not paid at the bank: {len(ours - paid)}")
    bad = sum(book['violations'].values()) + len(ours - paid) + sum(r[0] not in seen for r in rows) + len(rows) - len(states)
    lost = [d for d in paid - ours if states[d] != 'REVIEW']
    print('RESULT:', 'PASS' if not bad and not lost else f'FAIL {bad} {lost[:5]}')


if __name__ == '__main__':
    main()

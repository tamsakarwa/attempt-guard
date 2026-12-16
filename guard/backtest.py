"""Is the guard worth building here? Answer it from the gateway's own past attempts, without sending anything.

    python -m guard.backtest attempts.csv
    python -m guard.backtest --make-sample sample.csv       (made-up history, to try it out)

CSV columns: debit_id, merchant, bank, attempt (1, 2, ...), time (epoch seconds), result (SUCCESS | BUSINESS | TECH), amount (paise)
TECH must mean: the customer's bank failed or did not answer. BUSINESS: the bank answered no (for example low balance).

It replays the history through the same breaker code as the live service ("shadow mode") and reports, from what really
happened: how often banks were down long enough, what was wasted, and how often a pause would have been NEEDLESS.
It also asks whether the existing 3-hourly schedule would have saved the same debits, because that needs no new software.
It reads the whole file into memory: for a gateway's full volume, run it bank by bank or day by day.
"""
import argparse
import csv
import sys
from bisect import bisect_right
from collections import defaultdict

from .health import OPEN, BankHealth
from .policy import DAY, TEMPLATES, Config, hm, midnight, next_free

GO = dict(wrong_pause_share=.05, lost_per_100k=10)                       # the decision rule, fixed before seeing any data


def load(path):
    rows = []
    with open(path, encoding='utf-8-sig', newline='') as f:
        for i, r in enumerate(csv.DictReader(f), 2):
            try:
                if r['result'] not in ('SUCCESS', 'BUSINESS', 'TECH'):
                    raise ValueError('result must be SUCCESS, BUSINESS or TECH')
                rows.append((float(r['time']), r['bank'], r['debit_id'], r['result'], int(r['amount']), r['merchant'], int(r['attempt'])))
            except (KeyError, ValueError, TypeError) as e:
                sys.exit(f'line {i}: {e}')
    return sorted(rows)


def run(rows, cfg=Config(), step=5):
    h, pauses, open_now = BankHealth(cfg), [], {}
    probe_left, inside, i = {}, defaultdict(list), 0
    t = rows[0][0] // step * step
    while i < len(rows):
        t = max(t + step, rows[i][0] // step * step if not open_now else 0)
        batch = []
        while i < len(rows) and rows[i][0] < t:
            at, bank, d, res, amt, mer, n = rows[i]
            i += 1
            if bank in open_now:
                open_now[bank]['seen'].append((at, d, res))
                if probe_left.get(bank, 0) <= 0:                         # the live guard would have held this one
                    continue
                probe_left[bank] -= 1
            batch.append((bank, at, 'TECH' if res == 'TECH' else 'UP', 1, mer, n))
        h.report(batch)
        h.update(t)
        snap = h.snapshot(t)
        for bank, b in list(h.b.items()):
            is_open = snap.get(bank, ('',))[0] == OPEN
            if is_open and bank not in open_now:
                open_now[bank] = dict(bank=bank, start=t, seen=[], pid=b.probe_id)
            elif is_open and b.probe_id != open_now[bank]['pid']:
                open_now[bank]['pid'], probe_left[bank] = b.probe_id, cfg.probe_size
            elif not is_open and bank in open_now:
                p = open_now.pop(bank)
                pauses.append(dict(p, end=t))
                probe_left.pop(bank, None)
    pauses += [dict(p, end=rows[-1][0]) for p in open_now.values()]
    return pauses


def report(rows, pauses):
    by = defaultdict(list)
    for t, bank, d, res, amt, *_ in rows:
        by[d].append((t, res, bank, amt))
    normal = defaultdict(lambda: [0, 0])                                 # approval of attempts the bank answered
    for t, bank, d, res, amt, *_ in rows:
        if res != 'TECH':
            normal[bank][0] += res == 'SUCCESS'
            normal[bank][1] += 1
    held = sum(len(p['seen']) for p in pauses)
    held_ok = sum(r != 'TECH' for p in pauses for _, _, r in p['seen'])
    wrong = [p for p in pauses if p['seen'] and sum(r != 'TECH' for _, _, r in p['seen']) > len(p['seen']) / 2]
    lost = {d: v for d, v in by.items() if all(r == 'TECH' for _, r, _, _ in v)}
    # recoverable = the bank was really back later the same day: from some moment on, at least 80% of its next answers (up to
    # ten, at least three) were not technical failures. One lucky answer is not enough. unknown = nobody tried it again that day.
    seq, back_at = defaultdict(list), {}
    for t, bank, d, res, amt, *_ in rows:
        seq[bank].append((t, res != 'TECH'))
    for bank, v in seq.items():
        good = []
        for i, (t, up) in enumerate(v):
            nxt = [u for s, u in v[i:i + 10] if s < midnight(t) + DAY]
            if up and len(nxt) >= 3 and sum(nxt) >= .8 * len(nxt):
                good.append(t)
        back_at[bank] = good

    def next_up(bank, t):
        i = bisect_right(back_at[bank], t)
        return back_at[bank][i] if i < len(back_at[bank]) and back_at[bank][i] < midnight(t) + DAY else None
    in_pause = set()
    for p in pauses:
        tech = [t for t, _, r in p['seen'] if r == 'TECH']
        p['back'] = next_up(p['bank'], max(tech, default=p['start']))
        in_pause.update(d for _, d, _ in p['seen'])
    lost_all, lost = len(lost), {d: v for d, v in lost.items() if d in in_pause}      # only those a pause would have touched
    rec = {d: v for d, v in lost.items() if next_up(v[0][2], v[-1][0])}

    def other_schedule(v):
        """Would one of the 3-hourly attempts have met a working bank the same day? Working = at least 80% of up to ten
        answers were not technical failures: those of the next hour or, if there are fewer than three, the latest ones before."""
        t, answers = v[0][0], seq[v[0][2]]
        end = midnight(t) + DAY
        for gap in TEMPLATES['3-hourly']:
            t = next_free(t + gap)
            i = bisect_right(answers, (t, False))
            near = [up for s, up in answers[i:i + 10] if s < min(end, t + 3600)]
            if len(near) < 3:
                near = [up for s, up in answers[max(0, i - 10):i] if s >= end - DAY]
            if t < end and near and sum(near) >= .8 * len(near):
                return True
        return False
    cheap = sum(other_schedule(v) for v in rec.values())
    share = lambda b: normal[b][0] / normal[b][1] if normal[b][1] else 0
    paid = sum(share(v[0][2]) for v in rec.values())
    money = sum(share(v[0][2]) * v[0][3] for v in rec.values()) / 100
    return dict(debits=len(by), attempts=len(rows), days=round((rows[-1][0] - rows[0][0]) / DAY + .5), pauses=len(pauses), wrong_pauses=len(wrong),
                attempts_in_pauses=held, of_those_answered=held_ok, lost=lost_all, in_pause=len(lost), recoverable=len(rec), cheaper=cheap, unknown=len(lost) - len(rec), likely_paid=round(paid, 1),
                likely_rupees=round(money), list=sorted(pauses, key=lambda p: p['start'] - p['end'])[:10])


def show(r):
    print(f"{r['attempts']:,} attempts, {r['debits']:,} debits, about {r['days']} day(s)\n")
    print(f"Pauses the guard would have made      {r['pauses']}")
    print(f"  of these, bank was mostly answering {r['wrong_pauses']}   (needless pauses)")
    print(f"Attempts made while paused            {r['attempts_in_pauses']:,}, of which the bank answered {r['of_those_answered']:,}")
    print(f"Debits that lost EVERY attempt        {r['lost']:,}   (each one ended in a technical failure)")
    print(f"  during a detected outage            {r['in_pause']:,}")
    print(f"  bank was back the same day          {r['recoverable']:,}")
    print(f"    the 3-hourly schedule saves those too {r['cheaper']:,}")
    print(f"    only the guard could have helped    {r['recoverable'] - r['cheaper']:,}   <- the case for building it")
    print(f"  nobody tried that bank again that day {r['unknown']:,}   <- unknown: check ordinary UPI traffic at that bank")
    print(f"  recoverable ones likely paid        {r['likely_paid']:,} (about Rs {r['likely_rupees']:,}), at the bank's normal approval rate\n")
    for p in r['list']:
        print(f"  {p['bank']:16s} day {int((midnight(p['start']) // DAY) % 1000):3d}  {hm(p['start'])} to {hm(p['back']) if p['back'] else '?    '}  {len(p['seen']):6,} attempts in the pause")
    w, k = r['wrong_pauses'] / max(1, r['pauses']), (r['recoverable'] - r['cheaper']) / r['debits'] * 1e5
    go = r['pauses'] > 0 and w <= GO['wrong_pause_share'] and k >= GO['lost_per_100k']
    print(f"\nRule set in advance: at most {GO['wrong_pause_share']:.0%} needless pauses (here {w:.0%}) and at least {GO['lost_per_100k']} debits "
          f"per 100,000 that only the guard could help (here {k:.1f}).\nDECISION: {'worth a small live pilot' if go else 'NOT worth building on this data'}")
    if not go and r['cheaper']:
        print('Offer the 3-hourly schedule instead: it needs no new software.')
    return go


def make_sample(path, days=5, n=20_000, seed=3, quiet=False):
    """Made-up history of the DEFAULT schedule without a guard. Returns what really happened, to check the tool against."""
    import random
    from . import sim
    rng, truth = random.Random(seed), []
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['debit_id', 'merchant', 'bank', 'attempt', 'time', 'result', 'amount'])
        for k in range(days):
            bank = rng.choice(['SBI', 'PNB', 'Canara', 'HDFC'])
            out = {} if quiet or k % 2 else {bank: [(f'{rng.randrange(4, 7):02d}:{rng.randrange(60):02d}', round(rng.uniform(1, 7), 1))]}
            r = sim.day(out, 'hourly', False, n=n, seed=seed + k)
            info = {x[0]: x for x in r['rows']}
            for (d, n_), v in r['shard'].rail.book.items():
                w.writerow([f'{k}-{d}', info[d][1], info[d][2], n_, round(v[0] + k * DAY, 1), v[2], info[d][3]])
            truth.append((out, sum(p[0] == 0 for p in r['per'].values())))
    return truth


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('csv', nargs='?')
    ap.add_argument('--make-sample')
    a = ap.parse_args()
    if a.make_sample:
        for out, lost in make_sample(a.make_sample):
            print('outage:', out or 'none', '  debits that never reached a working bank:', lost)
        return
    if not a.csv:
        ap.error('give a CSV file')
    rows = load(a.csv)
    show(report(rows, run(rows)))


if __name__ == '__main__':
    main()

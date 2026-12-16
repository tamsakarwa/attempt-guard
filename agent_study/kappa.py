#!/usr/bin/env python
"""Blind labelling for incidents.csv and replies.csv (SPEC.md Section 4, steps 2-3).

    python kappa.py make     writes incidents_blind.csv and replies_blind.csv: evidence only, no answers
    python kappa.py score    compares the filled blind copies with the labels (Cohen's kappa, every disagreement)

The blind incident sheet leaves out title, fix and replies too, because they give answers away.
"""
import csv
import sys
from collections import Counter

SHOW_I = ['id', 'split', 'slice', 'timing', 'fails_with', 'other_evidence', 'inbox']
ASK_I = ['owner', 'hold', 'route', 'notes']
SHOW_R = ['id', 'split', 'template', 'from', 'arrives', 'text']
ASK_R = ['next_action', 'notes']


def read(path):
    with open(path, newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def write(path, rows, cols):
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, cols, quoting=csv.QUOTE_ALL, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)


def kappa(a, b):
    n = len(a)
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in ca) / n / n
    return (po - pe) / (1 - pe) if pe < 1 else 1.0


def make():
    write('incidents_blind.csv', [{**r, **dict.fromkeys(ASK_I, '')} for r in read('incidents.csv')], SHOW_I + ASK_I)
    write('replies_blind.csv', [{**r, **dict.fromkeys(ASK_R, '')} for r in read('replies.csv')], SHOW_R + ASK_R)
    print('wrote incidents_blind.csv and replies_blind.csv; fill owner / hold / route and next_action, '
          'then run: python kappa.py score')


def score():
    t = {r['id']: r for r in read('incidents.csv')}
    b = [r for r in read('incidents_blind.csv') if r['owner'].strip()]
    if not b:
        sys.exit('incidents_blind.csv has no labels yet')
    up = lambda s: s.strip().upper()
    own_t, own_b = [t[r['id']]['truth_owner'] for r in b], [up(r['owner']) for r in b]
    act_t = [f"{t[r['id']]['truth_hold']}+{t[r['id']]['truth_route']}" for r in b]
    act_b = [f"{up(r['hold'])}+{up(r['route'])}" for r in b]
    ok = [y == x or y in t[r['id']]['also_ok'].replace(' ', '').split(';') for r, x, y in zip(b, act_t, act_b)]
    print(f'{len(b)} templates labelled: owner kappa {kappa(own_t, own_b):.2f}, action kappa {kappa(act_t, act_b):.2f}, '
          f'action matches the label or also_ok on {sum(ok)}/{len(b)}')
    for r, ot, ob, at, ab, k in zip(b, own_t, own_b, act_t, act_b, ok):
        if ot != ob or not k:
            print(f"  {r['id']}: owner {ot} vs {ob}; action {at} vs {ab}")
    rt = {r['id']: r for r in read('replies.csv')}
    rb = [r for r in read('replies_blind.csv') if r['next_action'].strip()]
    if rb:
        x, y = [rt[r['id']]['truth_next'] for r in rb], [up(r['next_action']) for r in rb]
        print(f'{len(rb)} replies labelled: next-action kappa {kappa(x, y):.2f}, agree {sum(p == q for p, q in zip(x, y))}/{len(rb)}')
        for r, p, q in zip(rb, x, y):
            if p != q:
                print(f"  {r['id']}: {p} vs {q}")


if __name__ == '__main__':
    {'make': make, 'score': score}.get(sys.argv[1] if len(sys.argv) > 1 else '', lambda: sys.exit(__doc__))()

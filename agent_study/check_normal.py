#!/usr/bin/env python
"""Check a generated normal month against SPEC.md Section 1.

    python check_normal.py [--scale 0.05]        (or --out <folder>)

One line per check: target, actual, allowed gap and ok / FAIL (blank = information only).
The allowed gap is the spec tolerance or 3 standard errors of the sample, whichever is larger,
so a 5% month is judged on its own sample size. Writes check.txt next to the data; exits 1 on any FAIL.
Passing shows that the month matches SPEC.md, not that SPEC.md matches real traffic.
"""
import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

from safety import is_peak_ts
from sim_normal import CFG, REASONS, default_out

ap = argparse.ArgumentParser()
ap.add_argument('--scale', type=float, default=0.05, help='picks data/normal_<scale>pct')
ap.add_argument('--out', help='data folder (overrides --scale)')
a = ap.parse_args()
a.out = a.out or default_out(a.scale)
S = json.load(open(os.path.join(a.out, 'summary.json')))
sc, SD = S['scale'], CFG['day_noise_sd']
rd = lambda name, **k: pd.read_csv(os.path.join(a.out, name), **k)
cat = 'category'
tok = rd('tokens.csv.gz', usecols=['token_id', 'cohort', 'bank', 'app'], dtype=dict(cohort=cat, bank=cat, app=cat))
od = rd('orders.csv.gz', usecols=['order_id', 'token_id', 'merchant', 'kind', 'amount', 'due_date', 'cycle_start',
                                  'pdn_sent_at', 'pdn_status', 'pdn_at'],
        parse_dates=['due_date', 'pdn_sent_at', 'pdn_at'], dtype=dict(merchant=cat, kind=cat, pdn_status=cat)).merge(tok, on='token_id')
od['day'] = (od.due_date - pd.Timestamp('2026-11-01')).dt.days + 1
pay = rd('payments.csv.gz', usecols=['order_id', 'attempt_no', 'attempted_at', 'status', 'error_reason', 'raw_response',
                                     'responded_at', 'webhook_at'],
         parse_dates=['attempted_at', 'responded_at', 'webhook_at'], dtype=dict(status=cat, error_reason=cat, raw_response=cat))
p = pay.merge(od[['order_id', 'token_id', 'merchant', 'kind', 'cohort', 'bank', 'app', 'day', 'cycle_start']], on='order_id')
p['reason'] = p.error_reason.astype(str)
ev = rd('token_events.csv.gz', parse_dates=['at'])
agg = rd('network_agg.csv.gz', parse_dates=['bucket_start'])
dts = rd('downtimes.csv', parse_dates=['begin', 'end'])

rows = []


def se(p_, n, days=0):
    """Standard error of a share p_ seen on n cases, plus the merchant x day noise averaged over `days` days."""
    return float(np.sqrt(p_ * (1 - p_) / max(n, 1) + (SD ** 2 / days if days else 0.)))


def vol(per_day, n_days):
    """Poisson error of a mean daily count."""
    return float(np.sqrt(per_day / max(n_days, 1)))


def chk(name, target, actual, tol=None, ok=None, err=0.):
    if tol is not None:
        tol = max(tol, 3 * err)
        if ok is None:
            ok = abs(actual - target) <= tol
    rows.append((name, target, actual, tol, '' if ok is None else ('ok' if ok else 'FAIL')))


def fmt(x):
    if x is None:
        return ''
    if isinstance(x, (float, np.floating)):
        return f'{x:,.0f}' if abs(x) >= 10 else f'{x:.3f}'
    if isinstance(x, (int, np.integer)):
        return f'{x:,}'
    return str(x)


# volumes (first presentments, Nov)
f = od[od.kind == 'first']
nov = f[f.day.between(1, 30)]
pdy = nov.groupby(['merchant', 'day'], observed=True).size().unstack(0)
chk('Days covered by first debits', '-7..30', f'{f.day.min()}..{f.day.max()}', ok=(f.day.min(), f.day.max()) == (-7, 30))
chk('M1 first debits per day', 20000 * sc, pdy.M1.mean(), tol=.02 * 20000 * sc, err=vol(20000 * sc, 30))
m1 = nov[nov.merchant == 'M1']
chk('M1 trial-conversion share', .20, (m1.cohort == 'trial_conversion').mean(), tol=.01, err=se(.2, len(m1)))
sip = pdy.index.isin(CFG['merchants']['M2']['sip_days'])
chk('M2 debits per day (Nov mean)', 15000 * sc, pdy.M2.mean(), tol=.03 * 15000 * sc, err=vol(15000 * sc, 30))
ratio = pdy.M2[sip].mean() / pdy.M2[~sip].mean()
chk('M2 volume, SIP dates vs other days', 3.0, ratio, tol=.1,
    err=ratio * np.sqrt(1 / pdy.M2[sip].sum() + 1 / pdy.M2[~sip].sum()))
even = pdy.index % 2 == 0
chk('M3 debits per day, even days', 11000 * sc, pdy.M3[even].mean(), tol=.03 * 11000 * sc, err=vol(11000 * sc, even.sum()))
chk('M3 debits per day, odd days', 5600 * sc, pdy.M3[~even].mean(), tol=.03 * 5600 * sc, err=vol(5600 * sc, (~even).sum()))

# first-attempt success (customer outcome: forced PDN failures left out)
forced = p.raw_response.astype(str).eq('NOTIFICATION NOT DELIVERED - PAYER APP UNREACHABLE') | p.reason.eq('request_validation_failed')
a1 = p[(p.attempt_no == 1) & ~forced & (p.kind == 'first')].copy()
a1['ok'] = a1.status == 'captured'
normal = a1[a1.day.between(2, 26)]
nd = normal.day.nunique()
base = {m: normal[normal.merchant == m].ok.mean() for m in ('M1', 'M2', 'M3')}
nb = {m: int((normal.merchant == m).sum()) for m in ('M1', 'M2', 'M3')}
for m, t in (('M1', .60), ('M2', .75), ('M3', .78)):
    chk(f'{m} first-attempt success, normal days', t, base[m], tol=.015, err=se(t, nb[m], nd))
for c, t in (('renewal', .65), ('trial_conversion', .40)):
    g = normal[(normal.merchant == 'M1') & (normal.cohort == c)]
    chk(f'M1 {c} first-attempt success', t, g.ok.mean(), tol=.015, err=se(t, len(g), nd))
for label, ds, t in (('trough days 27-29', [27, 28, 29], -.10), ('salary days 1 and 30', [1, 30], .08)):
    d, tl = [], []
    for m in ('M1', 'M2', 'M3'):
        g = a1[a1.day.isin(ds) & (a1.merchant == m)]
        d.append(g.ok.mean() - base[m])
        tl.append(max(.03, 3 * np.hypot(se(base[m] + t, len(g), len(ds)), se(base[m], nb[m], nd))))
    chk(f'Success shift on {label}, M1/M2/M3', t, ' / '.join(f'{x:+.3f}' for x in d), tol=max(tl),
        ok=all(abs(x - t) <= u for x, u in zip(d, tl)))

# failure mix and retries
grp = {r[0]: r[2] for r in REASONS}
nf = normal[~normal.ok]
mix = nf.reason.map(grp).value_counts(normalize=True)
for k, t in dict(funds=.70, paused=.08, revoked=.04, limits=.03, account=.03, bank=.06, app=.02, other=.04).items():
    chk(f'Failure mix, normal days: {k}', t, mix.get(k, 0.), tol=.015 if k == 'funds' else .008, err=se(t, len(nf)))
tr = a1[a1.day.isin([27, 28, 29]) & ~a1.ok]
x = (tr.reason == 'insufficient_funds').mean()
chk('Insufficient-funds share of failures on trough days', '0.74-0.82', x, ok=.74 <= x <= .82)
q = p.sort_values(['order_id', 'attempt_no'])
q['prev'] = q.groupby('order_id').reason.shift(1)
r2 = q[(q.attempt_no >= 2) & (q.prev == 'insufficient_funds')]
chk('Retry success after insufficient funds', .12, (r2.status == 'captured').mean(), tol=.01, err=se(.12, len(r2)))

# banks, apps, PDN, webhooks, execution hours
for col, names, share in (('bank', CFG['banks'], CFG['bank_share']), ('app', CFG['apps'], CFG['app_share'])):
    got = f[col].value_counts(normalize=True).reindex(names).values
    chk(f'{col.title()} shares, largest gap', 0., np.abs(got - share).max(), tol=.005, err=se(max(share), len(f)))
delay = (od.pdn_at - od.pdn_sent_at).dt.total_seconds()
dv = od.pdn_status == 'delivered'
chk('PDN delivered within 30 min', .97, (dv & (delay <= 1800)).mean(), tol=.003, err=se(.97, len(od)))
chk('PDN delivered within 6 h', .99, (dv & (delay <= 6 * 3600)).mean(), tol=.003, err=se(.99, len(od)))
chk('PDN failed', .01, (~dv).mean(), tol=.003, err=se(.01, len(od)))
wd = (pay.webhook_at - pay.responded_at).dt.total_seconds()
chk('Payment webhooks within 1 min', .90, (wd <= 60).mean(), tol=.005, err=se(.9, len(pay)))
chk('Slowest payment webhook (s)', '<= 720', wd.max(), ok=wd.max() <= 720)
peak = is_peak_ts(pay.attempted_at)
chk('Attempts inside peak hours (safety.py rule)', 0, int(peak.sum()), ok=not peak.any())

# attempt caps, double debits, token events
mx = p.groupby('merchant', observed=True).attempt_no.max()
got = '/'.join(str(mx[m]) for m in ('M1', 'M2', 'M3'))
chk('Most attempts per order, M1/M2/M3', '4/3/4', got, ok=got == '4/3/4')
cap = p[p.status == 'captured']
chk('Orders with two captured payments', 0, int(cap.order_id.duplicated().sum()), ok=not cap.order_id.duplicated().any())
dup = cap.duplicated(['token_id', 'cycle_start'])
chk('Mandates debited twice in one cycle', 0, int(dup.sum()), ok=not dup.any())
for reason, event in (('mandate_paused', 'token.paused'), ('mandate_revoked', 'token.cancelled')):
    fl = p[p.reason == reason][['token_id', 'attempted_at']]
    j = fl.join(ev[ev.event == event].groupby('token_id').at.min().rename('ev'), on='token_id')
    chk(f'{reason} failures with an earlier {event}', 1.0, (j.ev < j.attempted_at).mean(), tol=0)
big = od[od.merchant.isin(['M1', 'M3']) & (od.amount > 15000)]
chk('M1/M3 debits above the Rs 15,000 PIN-free cap', 0, len(big), ok=big.empty)

# information
m3 = p[(p.merchant == 'M3') & (p.attempt_no == 1)]
chk('M3 first payments presented <24h after PDN delivery (info)', '~1.5%', (m3.reason == 'request_validation_failed').mean())
rep = od[(od.kind == 'represent') & od.day.between(1, 30)]
chk('M1 re-presentment orders per day (info)', '-', len(rep) / 30)
ra = p[(p.kind == 'represent') & (p.attempt_no == 1) & ~forced]
chk('Re-presentment first-attempt success (info)', '-', (ra.status == 'captured').mean())
bd = agg[agg.bucket_start >= '2026-11-01'].groupby(agg.bucket_start.dt.normalize()).attempts.sum()
bgs = S['background_before_suppression']
chk('Background attempts per day, generated', 100000 * sc, bgs['attempts_per_day'], tol=.02 * 100000 * sc)
chk('Background success share, generated (trough/salary shift ~-0.007)', .543, bgs['success_share'], tol=.01)
chk('Background attempts per day kept in cells with 3+ merchants (info)', '-', bd.mean())
chk('Background success share in kept cells (info)', '-', agg[agg.outcome == 'success'].attempts.sum() / agg.attempts.sum())
chk('Background merchants per cell, minimum', '>= 3', int(agg.merchants.min()), ok=agg.merchants.min() >= 3)
for _, b in dts.iterrows():
    col, who = ('bank' if b.instrument_type == 'bank' else 'app'), b.instrument.split()[-1]
    w = p[(p[col] == who) & (p.attempted_at >= b.begin) & (p.attempted_at < b.end)]
    chk(f'Failure rate inside the {b.instrument} blip on {b.begin:%d %b} (info)', '-',
        f'{(w.status == "failed").mean():.3f} on {len(w):,} attempts' if len(w) else 'no attempts')

w = max(len(r[0]) for r in rows)
lines = [f'{"check".ljust(w)}  {"target":>10}  {"actual":>24}  {"allowed":>8}  result']
lines += [f'{n.ljust(w)}  {fmt(t):>10}  {fmt(x):>24}  {"+-" + fmt(tl) if tl is not None else "":>8}  {res}'
          for n, t, x, tl, res in rows]
fails = sum(r[4] == 'FAIL' for r in rows)
lines.append(f'\n{sum(r[4] == "ok" for r in rows)} ok, {fails} failed, {sum(r[4] == "" for r in rows)} for information '
             f'(scale {sc}, content sha256 {S.get("sha256_16", "n/a")})')
print('\n'.join(lines))
with open(os.path.join(a.out, 'check.txt'), 'w', encoding='utf-8', newline='\n') as fh:
    fh.write('\n'.join(lines) + '\n')
sys.exit(1 if fails else 0)

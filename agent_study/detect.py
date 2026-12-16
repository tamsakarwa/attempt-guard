"""Detection shared by the rules baseline and the agent (SPEC Section 6, 'Detection').

It scans the last two days of a case in 30-minute bins and returns alert groups; the biggest group is
the incident both policies decide on. It sees only the generated tables (never the fault specs).

Cell = merchant x bank x app x reason (reason = Razorpay's error_reason, or the raw text when the
reason is empty). Thresholds are written for the full month and scaled down for smaller builds.
"""
import numpy as np
import pandas as pd
from scipy.stats import binom

import safety
import world
from world import day_ts, day_of

BIN = 30                                    # minutes
CHECK = {'M1': '05:00', 'M2': '07:00', 'M3': '04:00'}   # when each merchant's order batch is usually done
NOTICE_WORDS = ('maintenance', 'will not be processed', 'downtime')


def thr(n, scale):
    return max(3.0, n * scale)


def prep(C):
    X = world.joined(C)
    X['day'] = day_of(X.attempted_at).astype(int)
    X['bin'] = (X.attempted_at.dt.hour * 60 + X.attempted_at.dt.minute) // BIN
    X['failed'] = X.status != 'captured'
    X['key'] = X.error_reason.astype(object).where(X.error_reason.notna(), X.raw_response)
    return X


def bin_end(d, b):
    return day_ts(d) + pd.Timedelta(minutes=(b + 1) * BIN)


def failure_alerts(X, days, scale):
    F = X[X.failed].groupby(['day', 'bin', 'merchant', 'bank', 'app', 'key']).size()
    A = X.groupby(['day', 'bin', 'merchant', 'bank', 'app']).size()
    Am = X.groupby(['day', 'bin', 'merchant']).size()
    out = []
    for D in days:
        if D not in F.index.get_level_values(0):
            continue
        Fd = F.xs(D, level='day')
        base = [F.xs(D - 2 * k, level='day') if (D - 2 * k) in F.index.get_level_values(0) else Fd.iloc[:0]
                for k in range(1, 5)]
        usual = sum(b.reindex(Fd.index, fill_value=0) for b in base) / 4
        am_d = Am.xs(D, level='day')
        am_b = sum(Am.xs(D - 2 * k, level='day').reindex(am_d.index, fill_value=0)
                   for k in range(1, 5) if (D - 2 * k) in Am.index.get_level_values(0)) / 4
        ratio = (am_d / am_b.replace(0, np.nan)).fillna(1.0).clip(0.2, 5)
        idx_m = Fd.index.droplevel(['bank', 'app', 'key'])
        usual = usual * ratio.reindex(idx_m).fillna(1.0).to_numpy()
        # binomial test against the cell's own baseline failure rate
        cell = Fd.index.droplevel('key')
        a_d = A.xs(D, level='day').reindex(cell).fillna(0).to_numpy()
        a_b = sum(A.xs(D - 2 * k, level='day').reindex(cell).fillna(0).to_numpy()
                  for k in range(1, 5) if (D - 2 * k) in A.index.get_level_values(0))
        f_b = usual.to_numpy() / np.maximum(ratio.reindex(idx_m).fillna(1.0).to_numpy(), 1e-9) * 4
        rate = np.clip(f_b / np.maximum(a_b, 1), 1e-4, 1)
        c = Fd.to_numpy()
        p = binom.sf(c - 1, a_d.astype(int), rate)
        spike = (c >= 3 * usual.to_numpy()) & (c >= usual.to_numpy() + thr(15, scale))
        binomial = (p < 1e-3) & (c - a_d * rate >= thr(20, scale))
        # NEW: reason unseen for this merchant in the 7 days before, and more than 20 so far today
        prev = F[(F.index.get_level_values('day') >= D - 7) & (F.index.get_level_values('day') < D)]
        seen = set(zip(prev.index.get_level_values('merchant'), prev.index.get_level_values('key')))
        mk = Fd.groupby(['merchant', 'key', 'bin']).sum().groupby(level=['merchant', 'key']).cumsum()
        new_first = {}
        for (m, k, b), v in mk.items():
            if (m, k) not in seen and v > thr(20, scale) and (m, k) not in new_first:
                new_first[(m, k)] = b
        df = Fd.reset_index(name='count')
        df['usual'] = usual.to_numpy()
        df['p'] = p
        df['day'] = D
        df['why'] = np.where(spike, 'SPIKE', np.where(binomial, 'BINOMIAL', ''))
        nb = df.apply(lambda r: new_first.get((r.merchant, r.key), 99), axis=1)
        df.loc[(df.bin >= nb) & (nb < 99), 'why'] = df.loc[(df.bin >= nb) & (nb < 99), 'why'].radd('NEW ').str.strip()
        out.append(df[df.why != ''])
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def outcome_gap(X, days, scale):
    late = X[(X.webhook_at.isna()) | (X.webhook_at - X.attempted_at > pd.Timedelta(minutes=15))]
    G = late.groupby(['day', 'bin', 'merchant']).size()
    rows = []
    for (D, b, m), c in G.items():
        if D not in days:
            continue
        usual = np.mean([G.get((D - 2 * k, b, m), 0) for k in range(1, 5)])
        if c >= max(thr(20, scale), 3 * usual):
            rows.append(dict(kind='OUTCOME_GAP', day=D, bin=b, merchant=m, count=int(c), usual=usual,
                             at=bin_end(D, b) + pd.Timedelta(minutes=15)))
    return rows


def flow_gaps(C, X, days, scale):
    """Faults where nothing fails: orders not created, notifications not delivered, debits not presented,
    retries not run. Each step is checked when it usually finishes; baselines are same-parity medians
    (M2's SIP dates make plain averages useless)."""
    O, rows = C['O'], []
    O = O.assign(cday=day_of(O.created_at).astype(int), dday=day_of(O.due_date).astype(int))
    med = lambda v: float(np.median(v))
    for D in days:
        for m, hm in CHECK.items():
            chk = day_ts(D, hm)
            tod = pd.Timedelta(hours=int(hm[:2]), minutes=int(hm[3:]))
            mo = O[O.merchant == m]
            mf = mo[mo.kind == 'first']
            tk = C['T'][C['T'].merchant.astype(str) == m]
            # expected = mandates whose rule day falls tomorrow x the usual share created by this time
            sched = lambda d: max(1, int(((tk.rule_day == day_ts(d + 1).day) & (tk.registered_at < day_ts(d))).sum()))
            cnt = lambda d: int(((mf.cday == d) & (mf.created_at <= day_ts(d) + tod)).sum())
            exp = sched(D) * med([cnt(D - k) / sched(D - k) for k in range(1, 8)])
            got = cnt(D)
            if exp >= thr(200, scale) and got < .8 * exp:
                rows.append(dict(kind='FLOW_GAP', step='orders', day=D, merchant=m, at=chk, count=int(exp - got),
                                 usual=exp, got=got, flow=str(mo.flow.iloc[0]),
                                 due_at=day_ts(D + 1, '05:00') if m != 'M3' else day_ts(D + 1, '06:00')))
            # notifications delivered within 2h of creation, for today's orders
            od = mo[mo.cday == D]
            if len(od) >= thr(200, scale):
                ok = (od.pdn_webhook_at.notna() & (od.pdn_webhook_at <= od.created_at + pd.Timedelta(hours=2)))
                if ok.mean() < .8:
                    rows.append(dict(kind='FLOW_GAP', step='notifications', day=D, merchant=m,
                                     at=chk + pd.Timedelta(hours=2), count=int((~ok).sum()), usual=len(od),
                                     got=int(ok.sum()), flow=str(od.flow.iloc[0])))
    # first attempts: orders due today with no attempt by 10:00, per merchant x app
    first = X[X.attempt_no == 1].groupby('order_id').attempted_at.min()
    T = C['T'].set_index('token_id')
    O2 = O.assign(app=O.token_id.map(T.app).astype(str), t1=O.order_id.map(first))
    for D in days:
        cut = lambda d: day_ts(d, '10:00')
        for (m, a), g in O2[O2.dday.isin([D - 2 * k for k in range(0, 5)])].groupby(['merchant', 'app']):
            share = lambda d: ((g.dday == d) & (g.t1 <= cut(d))).sum() / max(1, (g.dday == d).sum())
            n = int((g.dday == D).sum())
            base = med([share(D - 2 * k) for k in range(1, 5)])
            got = share(D)
            if n >= thr(200, scale) / 4 and got < .8 * base:
                rows.append(dict(kind='FLOW_GAP', step='presented', day=D, merchant=m, app=a, at=cut(D),
                                 count=int(n * (base - got)), usual=base, got=float(got),
                                 flow=str(g.flow.iloc[0])))
    # retries: attempt k run for orders whose attempt k-1 failed with a retryable reason
    P = X.sort_values('attempted_at')
    nxt = P.set_index(['order_id', 'attempt_no']).attempted_at
    no_retry = {'mandate_revoked', 'mandate_expired'}
    gap_h = pd.Series(world.GAP_H)
    tries = pd.Series(world.RETRIES)
    prev = P[P.failed & ~P.key.isin(no_retry) & ~P.raw_response.str.startswith('NOTIFICATION NOT DELIVERED', na=False)]
    prev = prev[prev.attempt_no < 1 + prev.merchant.map(tries)]
    secs = (prev.attempted_at - world.DAY1).dt.total_seconds() + prev.merchant.map(gap_h) * 3600
    due = world.DAY1 + pd.to_timedelta(safety.next_allowed(secs.to_numpy()) + 90 * 60, unit='s')
    done = pd.Series(list(zip(prev.order_id, prev.attempt_no + 1))).isin(set(nxt.index)).to_numpy()
    R = pd.DataFrame(dict(merchant=prev.merchant.to_numpy(), k=prev.attempt_no.to_numpy() + 1, due=due, done=done))
    R['dday'] = day_of(R.due).astype(int)
    R['hr'] = R.due.dt.hour
    for D in days:
        for (m, k, h), g in R[R.dday == D].groupby(['merchant', 'k', 'hr']):
            base = [R[(R.dday == D - 2 * j) & (R.merchant == m) & (R.k == k) & (R.hr == h)].done.mean() for j in range(1, 5)]
            base = med([b for b in base if b == b] or [1.0])
            got = g.done.mean()
            if len(g) >= thr(200, scale) / 4 and got < .8 * base:
                rows.append(dict(kind='FLOW_GAP', step='retries', day=D, merchant=m, k=int(k),
                                 at=day_ts(D) + pd.Timedelta(hours=h + 1), count=int(len(g) * (base - got)),
                                 usual=base, got=float(got), flow='coupled' if m != 'M3' else 'decoupled'))
    return rows


def feed_gap(C, days):
    N = C['N']
    N = N[day_of(N.bucket_start).isin(days)]
    late = N[N.loaded_at - (N.bucket_start + pd.Timedelta(minutes=15)) > pd.Timedelta(minutes=15)]
    if late.empty:
        return []
    b0 = late.bucket_start.min()
    return [dict(kind='FEED_GAP', day=int(day_of(pd.Series([b0])).iloc[0]), at=b0 + pd.Timedelta(minutes=30),
                 count=int(late.bucket_start.nunique()), usual=0, first_bucket=b0,
                 last_bucket=late.bucket_start.max(), backfill_at=late.loaded_at.max())]


def notices(C, days):
    IN = C['IN']
    lo, hi = day_ts(min(days) - 1), day_ts(max(days) + 1)
    rows = []
    for _, r in IN[(IN['at'] >= lo) & (IN['at'] < hi)].iterrows():
        txt = f'{r.subject} {r.body}'.lower()
        if any(w in txt for w in NOTICE_WORDS):
            rows.append(dict(kind='NOTICE', day=int(day_of(pd.Series([r['at']])).iloc[0]), at=r['at'], count=1, usual=0,
                             inbox_id=r.id, sender=r.sender, text=f'{r.subject}: {r.body}'))
    return rows


def run(C, scale):
    """All alert groups for the scan days, biggest first. Each group is one candidate incident."""
    d_last = C['days'][1]
    days = [d_last - 1, d_last]
    X = prep(C)
    fa = failure_alerts(X, days, scale)
    groups = []
    if len(fa):
        fa['at'] = [bin_end(d, b) for d, b in zip(fa.day, fa.bin)]
        for key, g in fa.groupby('key'):
            tier = 3 if g.why.str.contains('NEW').any() else 2 if g.why.str.contains('SPIKE').any() else 1
            groups.append(dict(kind='FAILURES', key=key, at=g['at'].min(), score=float((g['count'] - g.usual).sum()),
                               tier=tier, alerts=g))
    gap = outcome_gap(X, days, scale) + flow_gaps(C, X, days, scale) + feed_gap(C, days)
    for kind in ('OUTCOME_GAP', 'FLOW_GAP', 'FEED_GAP'):
        rows = [r for r in gap if r['kind'] == kind]
        for sub in sorted({(r.get('merchant'), r.get('step')) for r in rows}, key=str):
            rs = [r for r in rows if (r.get('merchant'), r.get('step')) == sub]
            groups.append(dict(kind=kind, key=f'{kind}:{sub[0]}:{sub[1]}', at=min(r['at'] for r in rs),
                               score=float(sum(r['count'] - (0 if kind != 'OUTCOME_GAP' else r['usual']) for r in rs)),
                               tier=2, alerts=pd.DataFrame(rs)))
    for r in notices(C, days):
        groups.append(dict(kind='NOTICE', key=f'NOTICE:{r["inbox_id"]}', at=r['at'], score=0.5, tier=2,
                       alerts=pd.DataFrame([r])))
    groups.sort(key=lambda g: (-g['tier'], -g['score']))
    return groups, X

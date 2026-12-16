"""Rs replay for the 10 pre-registered test templates (SPEC Section 8).

Each affected debit is replayed under one policy's actions with the same random draws as every other
policy (common random numbers from latent.csv.gz): attempt k pays if the debit is outside the fault
and u_k < the customer's own success chance (first try, or after a fault failure) or the generator's
retry chance for the customer's own failure reason. A held debit keeps its attempts and is presented
again after the release, at a cost of `delay_pts` points of success per day of delay.

This is a model of the outcome, built on the month's draws; it does not re-run the generator.
Rules of the replay (also in README):
  - the fault ends at its own end time ('auto'), or fix_h hours after the right party is reached ('route'),
    or at a fixed time if the right party was reached before it ('abs');
  - a wrong escalation costs 12h before the right party is reached; no route at all (NONE / WAIT) on a
    fault that needs one leaves it to a person who notices after `notice_h`; HUMAN = a person decides
    after the approval wait;
  - release = fault end + canary in the next non-peak window + 30 min; a hold lasts at most 48h; a
    release after the notified debit date needs a fresh PDN (+24h);
  - STOP drops the remaining attempts of the cycle.
"""
import numpy as np
import pandas as pd

import safety
import sim_normal
import world
from inject import slice_mask, u_of, tod_min
from world import day_ts

REPLAY = ['T03', 'T11', 'T12', 'T15', 'T17', 'T38', 'T48', 'T52', 'T54', 'T58']
H = 3600


def secs(ts):
    return (pd.to_datetime(ts) - world.DAY1).dt.total_seconds().to_numpy()


def from_secs(x):
    return world.DAY1 + pd.to_timedelta(np.round(x), unit='s')


def next_window(t):
    """Next non-peak time (seconds), plus 30 minutes for the canary to come back."""
    return safety.next_allowed(np.atleast_1d(t))[0] + 1800


APPROVAL_MODES = ('office', 'oncall')   # 'office' is the pre-registered rule; 'oncall' is a sensitivity run


def approval_wait(t, mode='office'):
    """'office': 15 minutes in office hours (Mon-Sat 10:00-19:00), else the next 10:00 (SPEC Section 1).
    'oncall': a 24x7 on-call approver answers a page in 15 minutes at any hour (added 12 Dec, after the
    first run: most AutoPay debits run 04:00-07:00, when an office-hours approver is asleep)."""
    t = pd.Timestamp(t)
    if mode == 'oncall':
        return t + pd.Timedelta(minutes=15)
    for _ in range(8):
        if t.dayofweek != 6 and 10 <= t.hour < 19:
            return t + pd.Timedelta(minutes=15)
        nxt = t.normalize() + pd.Timedelta(hours=10)
        t = nxt if t < nxt else nxt + pd.Timedelta(days=1)
    return t


def universe(case, W, act):
    """Orders the replay plays: those with a payment in the fault slice, plus those in the policy's held cells."""
    C, tr = case.data, case.truth
    P, O, T = C['P'], C['O'], C['T']
    ids = set(P.loc[P.payment_id.isin(tr['slice_ids'] | tr['hit_ids']), 'order_id'])
    ids |= set(tr.get('skipped_orders', []))
    slice_orders = set(ids)
    cells = act.get('cells')
    lo = tr['t0'] - pd.Timedelta(hours=6)
    hi = day_ts(C['days'][1] + 1)
    X = world.joined(C)
    X = X[(X.attempted_at >= lo) & (X.attempted_at < hi)]
    if cells is not None and len(cells):
        key = pd.MultiIndex.from_frame(X[['merchant', 'bank', 'app']])
        ids |= set(X.loc[key.isin(cells), 'order_id'])
    first = X[X.order_id.isin(ids)].sort_values('attempted_at').groupby('order_id').first()
    first['in_slice'] = first.index.isin(list(slice_orders))   # the fault's own orders (what a person would hold)
    return first


def play(case, W, first, act, delay_pts=2.0, notice_h=3.0):
    """act: dict(kind='status_quo'|'policy', hold, route, at, cells, right_route) -> per-order outcome."""
    s, tr = case.truth['spec'], case.truth
    n = len(first)
    if n == 0:
        return pd.DataFrame()
    L = W['L'].set_index('order_id').reindex(first.index)
    oid = first.index.to_series()
    s_ok = L.s.fillna(.6).to_numpy()
    cat = L.cat.map({k: i for i, k in enumerate(sim_normal.KEY)}).fillna(0).astype(int).to_numpy()   # name -> index
    U = np.column_stack([L[f'u{k}'].to_numpy() for k in range(1, 5)])
    miss = np.isnan(U)
    if miss.any():
        U[miss] = np.column_stack([u_of(oid + f'#{k}', 'replay') for k in range(1, 5)])[miss]
    mer = first.merchant.to_numpy()
    gap = pd.Series(mer).map(world.GAP_H).to_numpy() * H
    tries = 1 + pd.Series(mer).map(world.RETRIES).to_numpy()
    coupled = mer != 'M3'
    amount = first.amount.to_numpy()
    due_end = secs(pd.to_datetime(first.due_date) + pd.Timedelta(days=1))
    t0s, f_end = secs(pd.Series([tr['t0']]))[0], fault_end(case, act, notice_h)
    th = secs(pd.Series([act['at']]))[0] if act.get('hold') in ('HOLD', 'STOP') else np.inf
    # who is held: the policy's cells; with no cells (status quo, non-failure groups) the fault's own orders.
    # (Holding every order in the shared set would also hold healthy orders added for other policies.)
    in_hold = first['in_slice'].to_numpy(bool) if 'in_slice' in first else np.ones(n, bool)
    if act.get('cells') is not None:
        key = pd.MultiIndex.from_frame(first[['merchant', 'bank', 'app']])
        in_hold = key.isin(act['cells'])
    rel = min(next_window(f_end), th + 48 * H) if np.isfinite(th) else np.inf
    t = secs(first.attempted_at)
    quiet = in_hold & (act.get('owner') not in (None, 'CUSTOMER', 'NONE'))
    t_quiet = secs(pd.Series([act['owner_at']]))[0] if act.get('owner_at') is not None else np.inf
    paid_k = np.zeros(n, int)
    own_first = np.ones(n, bool)
    last_cat = cat.copy()
    delay = np.zeros(n)
    stopped = np.zeros(n, bool)
    broken_tries = np.zeros(n, int)
    nudges = np.zeros(n, int)
    alive = np.ones(n, bool)
    for k in range(1, 5):
        go = alive & (k <= tries)
        if not go.any():
            break
        # hold: attempts due inside the hold wait for the release
        held = go & in_hold & (t >= th) & (t < rel)
        if act.get('hold') == 'STOP':
            stopped |= held
            go &= ~held
            alive &= ~held
        else:
            newt = np.where(held, rel, t)
            fresh = held & coupled & (newt > due_end + 24 * H)   # past the notified date: fresh PDN first
            newt = np.where(fresh, newt + 24 * H, newt)
            delay += np.where(held, (newt - t) / 86400, 0)
            t = np.where(held, safety.next_allowed(newt), t)
        rows = pd.DataFrame(dict(order_id=first.index, token_id=first.token_id, merchant=first.merchant.astype(str),
                                 bank=first.bank.astype(str), app=first.app.astype(str), cohort=first.cohort,
                                 kind=first.kind, amount=first.amount, amount_type=first.amount_type,
                                 reg_flow=first.reg_flow, notif_ref_format=first.notif_ref_format,
                                 registered_at=first.registered_at, created_at=first.created_at,
                                 attempt_no=k, attempted_at=from_secs(t)))
        flt = slice_mask(rows, s.sl, f"{tr['tid']}|{tr['variant']}", tr['d0'], {}).to_numpy().copy() if s.mode != 'none' else np.zeros(n, bool)
        flt &= (t >= t0s) & (t < f_end)
        if s.mode == 'skip_retries':
            skip = go & flt & (k > 1)
            alive &= ~skip
            go &= ~skip
            flt[:] = False
        elif s.share < 1:
            flt &= u_of(oid + f'#{k}', f"{tr['tid']}{tr['variant']}rep") < s.share
        p_own = np.where(own_first, s_ok, sim_normal.RETRY_P[np.clip(last_cat, 0, len(sim_normal.RETRY_P) - 1)])
        p_own = np.clip(p_own - delay_pts / 100 * delay, 0, 1)
        ok = go & ~flt & (U[:, k - 1] < p_own)
        broken_tries += go & flt
        # a recovery nudge goes out for each fault failure, unless the policy has already put the fault on a
        # party other than the customer (it can only stop nudges for the debits it is watching: in_hold)
        nudges += go & flt & ~(quiet & (t >= t_quiet))
        paid_k = np.where(ok & (paid_k == 0), k, paid_k)
        failed_own = go & ~flt & ~ok
        own_first = np.where(failed_own, False, own_first)        # after a fault failure the customer's draw is fresh
        alive &= ~ok
        t = np.where(go, safety.next_allowed(t + gap + 300), t)
    paid = paid_k > 0
    return pd.DataFrame(dict(order_id=first.index, amount=amount, paid=paid, paid_k=paid_k,
                             rs=np.where(paid, amount, 0), first=paid_k == 1, broken_tries=broken_tries,
                             nudges=nudges, stopped=stopped, delay_days=delay))


def fault_end(case, act, notice_h):
    s, tr = case.truth['spec'], case.truth
    t0, t1 = tr['t0'], tr['t1']
    kind, val = s.fix
    if kind == 'auto':
        return secs(pd.Series([t1]))[0]
    if act['kind'] == 'status_quo':
        reach = t0 + pd.Timedelta(hours=notice_h)
    elif act.get('right_route'):
        reach = act['route_at']
    elif act.get('route') in ('HUMAN',):
        reach = act['at']                                     # already includes the approval wait
    elif act.get('route') in ('NONE', 'WAIT', None):
        reach = t0 + pd.Timedelta(hours=notice_h)               # nobody asked: a person notices later
    else:
        reach = act['route_at'] + pd.Timedelta(hours=12)       # wrong escalation, then the right one
    if kind == 'route':
        end = reach + pd.Timedelta(hours=val)
    else:                                                       # 'abs': fixed time if reached before it
        n, hm = val[1:].split()
        fixed = day_ts(tr['d0'] + int(n), hm)
        end = max(fixed, reach + pd.Timedelta(hours=1))
    return secs(pd.Series([min(end, t1)]))[0] if s.end else secs(pd.Series([end]))[0]


def summarise(df):
    if df.empty:
        return dict(rs=0, rs_first=0, rs_retry=0, orders=0, broken_tries=0, nudges=0, stopped=0)
    return dict(rs=float(df.rs.sum()), rs_first=float(df.rs[df.first].sum()), rs_retry=float(df.rs[~df.first].sum()),
                orders=len(df), paid=int(df.paid.sum()), broken_tries=int(df.broken_tries.sum()),
                nudges=int(df.nudges.sum()), stopped=int(df.stopped.sum()))

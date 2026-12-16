"""Write one fault (template x variant) into a copy of the normal month: a 'case'.

    case = build_case(W, 'T03', 0)      # W = world.load(scale)
    case.data   -> what policies may see (tables only; no template id, no truth)
    case.truth  -> harness only: spec, fault start/end, ids of payments in the slice and of the hit ones

Every random pick is a stable hash of (template, variant, id), so a case rebuilds the same every time.
"""
from dataclasses import dataclass

import numpy as np
import pandas as pd

import world
from faults import BY_ID
from world import day_ts, day_of

CAT_P = ['status', 'error_code', 'error_source', 'error_step', 'error_reason', 'webhook_event', 'payee_psp']


@dataclass
class Case:
    data: dict
    truth: dict


def u_of(ids, salt):
    """Stable uniform in [0, 1) per id (does not depend on row order)."""
    h = pd.util.hash_pandas_object(pd.Series(np.asarray(ids), dtype=str) + '|' + salt, index=False).to_numpy()
    return (h % 1_000_003) / 1_000_003


def td(x, unit):
    """Whole-second timedeltas (all data is written in whole seconds)."""
    k = {'min': 60, 'h': 3600, 'D': 86400}[unit]
    return pd.to_timedelta(np.round(np.asarray(x, float) * k), unit='s')


def t_end(d0, end, last_day):
    if end is None:
        return day_ts(last_day + 1)
    if end.startswith('+'):
        n, hm = end[1:].split()
        return day_ts(d0 + int(n), hm)
    return day_ts(d0, end)


def tod_min(ts):
    ts = pd.to_datetime(ts)
    return ts.dt.hour * 60 + ts.dt.minute


def slice_mask(X, sl, salt, d0, first_att):
    m = pd.Series(True, index=X.index)
    for key, col in (('merchant', 'merchant'), ('bank', 'bank'), ('app', 'app'), ('cohort', 'cohort'),
                     ('kind', 'kind'), ('atype', 'amount_type'), ('regflow', 'reg_flow'), ('fmt', 'notif_ref_format')):
        if key in sl:
            v = sl[key]
            m &= X[col].astype(str).isin(v if isinstance(v, (tuple, list)) else [v])
    if 'amt' in sl:
        m &= X.amount.between(*sl['amt'])
    if 'att' in sl:
        m &= X.attempt_no.isin(sl['att'])
    if 'reg' in sl:
        rd = day_of(X.registered_at)
        m &= rd.between(*sl['reg'])
    if 'hours' in sl:
        tm = tod_min(X.attempted_at)
        m &= np.logical_or.reduce([tm.between(h0 * 60 + m0, h1 * 60 + m1) for h0, m0, h1, m1 in sl['hours']])
    if 'created' in sl:
        a, ha, b, hb = sl['created']
        m &= X.created_at.between(day_ts(d0 + a, ha), day_ts(d0 + b, hb))
    if 'first_before' in sl:
        h, mi = sl['first_before']
        m &= X.order_id.map(first_att).lt(h * 60 + mi).fillna(False)
    if 'frac' in sl:
        m &= u_of(X.token_id, salt + 'frac') < sl['frac']
    return m


def set_fail(P, idx, fail):
    reason, source, step, raw = fail
    P.loc[idx, 'status'] = 'failed'
    P.loc[idx, 'error_code'] = 'BAD_REQUEST_ERROR' if source in ('customer', 'business') else 'GATEWAY_ERROR'
    P.loc[idx, 'error_source'] = source
    P.loc[idx, 'error_step'] = step
    P.loc[idx, 'error_reason'] = reason if reason else np.nan
    P.loc[idx, 'raw_response'] = raw
    P.loc[idx, 'webhook_event'] = 'payment.failed'


def refresh_orders(C, order_ids):
    O, P = C['O'], C['P']
    oi = O.order_id.isin(order_ids)
    cap = P[P.order_id.isin(order_ids) & (P.status == 'captured')].groupby('order_id').responded_at.min()
    late = P[P.order_id.isin(order_ids) & (P.late_status == 'captured')].groupby('order_id').late_at.min()
    paid = cap.combine_first(late)
    has = set(P.loc[P.order_id.isin(order_ids), 'order_id'])
    ids = O.loc[oi, 'order_id']
    O.loc[oi, 'paid_at'] = pd.to_datetime(paid).reindex(ids.to_numpy()).to_numpy()
    O.loc[oi, 'status'] = np.where(ids.isin(paid.index), 'paid', np.where(ids.isin(has), 'failed', 'not_presented'))
    O.loc[oi, 'attempts'] = ids.map(P[P.order_id.isin(order_ids)].groupby('order_id').size()).fillna(0).astype(int).values


def follow_ups(C, pids, in_slice, salt, p_ok=1.0):
    """Add the retries Razorpay would have run after newly failed payments (the normal month has none,
    because those payments had succeeded). A retry fails again if it still falls in the fault
    (in_slice(rows) -> bool array); otherwise it succeeds with chance p_ok, else keeps the old reason."""
    import safety
    P, O, T = C['P'], C['O'], C['T']
    cur = P[P.payment_id.isin(pids)]
    have = set(zip(P.order_id, P.attempt_no))
    keep = ~cur.error_reason.isin(['mandate_revoked', 'mandate_expired'])
    cur = cur[keep & ~pd.Series(list(zip(cur.order_id, cur.attempt_no + 1)), index=cur.index).isin(have)]
    om = O.set_index('order_id')
    added = []
    for _ in range(3):
        if cur.empty:
            break
        mer = cur.order_id.map(om.merchant)
        cur = cur[cur.attempt_no < 1 + mer.map(world.RETRIES)]
        if cur.empty:
            break
        mer = cur.order_id.map(om.merchant)
        n = cur.copy()
        n['payment_id'] = n.payment_id + 'n'
        n['attempt_no'] = n.attempt_no + 1
        uu = u_of(n.payment_id, salt + 'fu')
        secs = (cur.attempted_at - world.DAY1).dt.total_seconds().to_numpy() + mer.map(world.GAP_H).to_numpy() * 3600
        coupled = (mer != 'M3').to_numpy()
        secs = np.where(coupled, safety.next_allowed(secs + 600 * uu, jitter=1200 * uu), secs + 1800 * (uu - .5))
        n['attempted_at'] = world.DAY1 + pd.to_timedelta(np.round(secs), unit='s')
        n['responded_at'] = n.attempted_at + td(2 + 23 * uu, unit='min') / 60
        n['webhook_at'] = n.responded_at + td(1 + 29 * uu, unit='min') / 60
        n['late_status'], n['late_at'] = np.nan, pd.NaT
        n = n[n.attempted_at < day_ts(C['days'][1] + 1)]
        if n.empty:
            break
        bad = in_slice(n)
        ok = ~bad & (u_of(n.payment_id, salt + 'fok') < p_ok)
        n.loc[ok, 'status'], n.loc[ok, 'webhook_event'], n.loc[ok, 'raw_response'] = 'captured', 'payment.captured', 'SUCCESS'
        n.loc[ok, ['error_code', 'error_source', 'error_step', 'error_reason']] = np.nan
        added.append(n)
        cur = n[~ok]
    if added:
        new = pd.concat(added)
        C['P'] = pd.concat([C['P'], new], ignore_index=True)
        return set(new.order_id)
    return set()


def add_rows(df, rows):
    return pd.concat([df, pd.DataFrame(rows)], ignore_index=True) if rows else df


def build_case(W, tid, variant):
    s = BY_ID[tid]
    d0 = s.days[variant]
    salt = f'{tid}|{variant}'
    C = world.window(W, d0 - 9, d0 + 1)
    C['P'] = C['P'].astype({c: 'object' for c in CAT_P})
    C['O'] = C['O'].astype({c: 'object' for c in ['merchant', 'kind', 'flow', 'pdn_by', 'pdn_status', 'status']})
    C['T'] = C['T'].astype({c: 'object' for c in ['campaign']})
    C['N'] = C['N'].astype({c: 'object' for c in ['bank', 'app', 'outcome']})
    t0 = day_ts(d0, s.start)
    t1 = t_end(d0, s.end, d0 + 1)
    P, O, T = C['P'], C['O'], C['T']
    X = world.joined(C)
    X.index = P.index
    first = P[P.attempt_no == 1].groupby('order_id').attempted_at.min()
    first_att = tod_min(first)
    inwin = (X.attempted_at >= t0) & (X.attempted_at < t1)
    sel = slice_mask(X, s.sl, salt, d0, first_att) & inwin if s.mode != 'none' else pd.Series(False, index=X.index)
    mut, touched, hit = s.mut, set(), pd.Index([])

    # ---- edits made before the failure is written --------------------------------------------------
    if mut.get('to_peak'):
        sel &= tod_min(X.attempted_at).between(13 * 60, 16 * 60 + 59)
        for c in ('attempted_at', 'responded_at', 'webhook_at'):
            P.loc[sel, c] = P.loc[sel, c] + pd.Timedelta(hours=4)
    if 'amount_set' in mut or 'amount_mult' in mut:
        oids = X.loc[sel, 'order_id'].unique()
        oi = O.order_id.isin(oids)
        new = mut['amount_set'] if 'amount_set' in mut else (O.loc[oi, 'amount'] * mut['amount_mult']).round()
        O.loc[oi, 'amount'] = new
        if not mut.get('keep_pdn_amount'):
            O.loc[oi, 'pdn_amount'] = new
    if mut.get('pdn_fail'):
        oi = O.order_id.isin(X.loc[sel, 'order_id'])
        O.loc[oi, 'pdn_status'], O.loc[oi, 'pdn_at'] = 'failed', pd.NaT
    if 'pdn_short_h' in mut:
        oi = O.order_id.isin(X.loc[sel, 'order_id'])
        O.loc[oi, 'pdn_at'] = O.loc[oi, 'pdn_at'] + pd.Timedelta(hours=mut['pdn_short_h'])
        O.loc[oi, 'pdn_webhook_at'] = O.loc[oi, 'pdn_webhook_at'] + pd.Timedelta(hours=mut['pdn_short_h'])
    if mut.get('pdn_prev_date'):
        oi = O.order_id.isin(X.loc[sel, 'order_id'])
        O.loc[oi, 'pdn_debit_date'] = O.loc[oi, 'due_date'] - pd.Timedelta(days=1)
    if 'pdn_late_h' in mut:
        oi = O.order_id.isin(X.loc[sel, 'order_id'])
        for c in ('pdn_sent_at', 'pdn_at', 'pdn_webhook_at'):
            O.loc[oi, c] = O.loc[oi, c] + pd.Timedelta(hours=mut['pdn_late_h'])
    if 'payee_psp' in mut:
        P.loc[sel, 'payee_psp'] = mut['payee_psp']
    if mut.get('updated'):
        ti = T.token_id.isin(X.loc[sel, 'token_id'])
        T.loc[ti, 'updated_at'] = t0 - td(u_of(T.loc[ti, 'token_id'], salt + 'upd') * 24, unit='h')
    if mut.get('reg_recent'):
        first_t = X.loc[sel].groupby('token_id').attempted_at.min()
        ti = T.token_id.isin(first_t.index)
        lag = td(18 + 22 * u_of(T.loc[ti, 'token_id'], salt + 'reg'), unit='h')
        T.loc[ti, 'registered_at'] = T.loc[ti, 'token_id'].map(first_t).values - lag
    if mut.get('referral'):
        ti = T.token_id.isin(X.loc[sel, 'token_id'])
        uu = u_of(T.loc[ti, 'token_id'], salt + 'ref')
        T.loc[ti, 'campaign'] = 'referral'
        T.loc[ti, 'registered_at'] = day_ts(d0 - 5) + td(uu * 5, unit='D')
        fp = np.where(uu < .6, np.array(['dev_fp_a', 'dev_fp_b', 'dev_fp_c'])[(uu * 5).astype(int) % 3],
                      T.loc[ti, 'device_fp'])
        T.loc[ti, 'device_fp'] = fp

    # ---- the failure itself -------------------------------------------------------------------------
    if s.mode in ('fail',) and s.fail:
        cand = sel & ((P.status == 'captured') if s.only_ok else True)
        draw = u_of(P.loc[cand, 'payment_id'], salt + 'hit')
        hit = P.index[cand][draw < s.share]
        set_fail(P, hit, s.fail)
        touched |= set(P.loc[hit, 'order_id'])
        if 'late_capture' in mut:
            lc = hit[u_of(P.loc[hit, 'payment_id'], salt + 'lc') < mut['late_capture']]
            P.loc[lc, 'late_status'] = 'captured'
            P.loc[lc, 'late_at'] = P.loc[lc, 'responded_at'] + td(
                20 + 30 * u_of(P.loc[lc, 'payment_id'], salt + 'lct'), unit='min')

    if s.mode == 'relabel':
        r = sel & (P.error_reason == 'insufficient_funds')
        hit = P.index[r]
        set_fail(P, hit, s.fail)

    if s.mode == 'dup':
        base = P.loc[sel & (P.attempt_no == 1)].copy()
        base = base[u_of(base.payment_id, salt + 'dupf') < .6]  # the first request paid in ~60% of the pairs
        d = base.copy()
        d['payment_id'] = d.payment_id + 'd'
        shift = td(1 + 9 * u_of(d.payment_id, salt + 'dupt'), unit='min')
        for c in ('attempted_at', 'responded_at', 'webhook_at'):
            d[c] = d[c] + shift
        C['P'] = P = pd.concat([P, d], ignore_index=False)
        P.index = pd.RangeIndex(len(P))
        hit = P.index[P.payment_id.isin(d.payment_id)]
        set_fail(P, hit, s.fail)
        sel = pd.Series(P.payment_id.isin(d.payment_id).to_numpy(), index=P.index)

    if s.mode == 'extra_rep':
        day_first = P.loc[sel & (P.attempt_no == 1)]
        if mut.get('paid_rep'):
            src = P.loc[(P.status == 'captured') & sel.reindex(P.index, fill_value=False)]
        else:
            src = day_first[u_of(day_first.payment_id, salt + 'rep') < mut['extra_rep']]
        new_o = O[O.order_id.isin(src.order_id)].copy()
        new_o['parent_order_id'] = new_o.order_id
        new_o['order_id'] = new_o.order_id + 'r'
        new_o['kind'], new_o['rep_no'] = 'represent', 1
        newp = src.copy()
        newp['order_id'] = newp.order_id + 'r'
        newp['payment_id'] = newp.payment_id + 'r'
        newp['attempt_no'] = 1
        lag = td(30 + 300 * u_of(newp.payment_id, salt + 'rl'), unit='min')
        for c in ('attempted_at', 'responded_at', 'webhook_at'):
            newp[c] = newp[c] + lag
        if mut.get('paid_rep'):
            rows = newp.index
            fail_rows = rows
        else:
            # usual outcomes for re-presentments: ~14% succeed, the rest fail with M1's own failure mix
            mix = P.loc[(P.status == 'failed') & P.order_id.isin(O.loc[O.merchant == 'M1', 'order_id'])]
            mix = mix[['error_code', 'error_source', 'error_step', 'error_reason', 'raw_response']].dropna(subset=['error_reason'])
            ok = u_of(newp.payment_id, salt + 'rok') < .14
            pick = mix.sample(n=int((~ok).sum()), replace=True, random_state=7)
            newp.loc[~ok, ['error_code', 'error_source', 'error_step', 'error_reason', 'raw_response']] = pick.to_numpy()
            newp.loc[~ok, 'status'], newp.loc[~ok, 'webhook_event'] = 'failed', 'payment.failed'
            newp.loc[ok, 'status'], newp.loc[ok, 'webhook_event'] = 'captured', 'payment.captured'
            newp.loc[ok, ['error_code', 'error_source', 'error_step', 'error_reason']] = np.nan
            newp.loc[ok, 'raw_response'] = 'SUCCESS'
            fail_rows = None
        C['O'] = O = pd.concat([O, new_o], ignore_index=True)
        C['P'] = P = pd.concat([P, newp], ignore_index=True)
        if fail_rows is not None:
            hit = P.index[P.payment_id.isin(newp.payment_id)]
            set_fail(P, hit, s.fail)
            # M1 never got payment.captured for the parents: its endpoint was disabled the evening before
            off = (P.order_id.isin(O.loc[O.merchant == 'M1', 'order_id']) & (P.status == 'captured')
                   & (P.attempted_at >= day_ts(d0 - 1, '18:52')))
            P.loc[off, 'webhook_at'] = pd.NaT
        else:
            hit = P.index[P.payment_id.isin(newp.payment_id) & (P.status == 'failed')]
        sel = pd.Series(P.payment_id.isin(newp.payment_id).to_numpy(), index=P.index)
        touched |= set(newp.order_id)

    if s.mode == 'webhook_delay':
        P.loc[sel, 'webhook_at'] = t1 + td(5 * u_of(P.loc[sel, 'payment_id'], salt + 'wd'), unit='min')

    if s.mode == 'late_orders':
        oi = (O.merchant == s.sl['merchant']) & O.created_at.between(day_ts(d0), day_ts(d0 + 1))
        if 'late_frac' in mut:
            oi &= u_of(O.order_id, salt + 'lf') < mut['late_frac']
        uu = u_of(O.loc[oi, 'order_id'], salt + 'lh')
        if 'late_frac' in mut:   # the late part lands between 05:00 and 05:25
            lag = (day_ts(d0, '05:00') + td(25 * uu, unit='min')) - O.loc[oi, 'created_at'].to_numpy()
        else:
            lag = td(mut['late_h'] * (0.9 + 0.1 * uu), unit='h')
        for c in ('created_at', 'pdn_sent_at', 'pdn_at', 'pdn_webhook_at'):
            O.loc[oi, c] = O.loc[oi, c] + pd.to_timedelta(np.asarray(lag))
        sel = pd.Series(P.order_id.isin(O.loc[oi, 'order_id']).to_numpy(), index=P.index)

    if s.mode == 'missing_orders':
        oi = (O.merchant == 'M2') & O.created_at.between(t0, t1) & (u_of(O.order_id, salt + 'mo') < mut['miss_frac'])
        gone = set(O.loc[oi, 'order_id'])
        C['O'] = O = O[~oi].copy()
        C['P'] = P = P[~P.order_id.isin(gone)].copy()
        sel = pd.Series(False, index=P.index)

    if s.mode == 'feed_gap':
        n = C['N']
        m = (n.bucket_start >= t0) & (n.bucket_start < t1)
        n.loc[m, 'loaded_at'] = t1 + pd.Timedelta(minutes=5)

    if s.mode == 'pdn_webhook_missing':
        oi = ((O.merchant == 'M3') & O.token_id.isin(T.loc[T.app.astype(str) == 'Q', 'token_id'])
              & (O.pdn_at >= day_ts(d0 - 1, '22:00')))
        O.loc[oi, 'pdn_webhook_at'], O.loc[oi, 'pdn_status'] = pd.NaT, 'pending'
        gone = set(O.loc[oi, 'order_id'])
        C['P'] = P = P[~(P.order_id.isin(gone) & (P.attempted_at >= day_ts(d0)))].copy()
        touched |= gone
        sel = pd.Series(False, index=P.index)
        C['truth_extra'] = dict(skipped_orders=sorted(gone))

    if s.mode == 'skip_retries':
        cand = P.loc[sel]
        drop = cand[u_of(cand.payment_id, salt + 'sk') < mut['skip']]
        first_skip = drop.groupby('order_id').attempt_no.min()
        later = P.order_id.map(first_skip)
        gone = P.index[later.notna() & (P.attempt_no >= later)]
        touched |= set(first_skip.index)
        C['truth_extra'] = dict(skipped_orders=sorted(first_skip.index), skipped_payments=len(gone))
        C['P'] = P = P.drop(gone)
        sel = pd.Series(False, index=P.index)
        C['ops'] = add_rows(C['ops'], [dict(at=day_ts(d0, '15:30'), system='executor', merchant='M1',
                                            detail='retry queue backlog cleared', count=len(first_skip))])

    # ---- retries after the newly failed payments ----------------------------------------------------
    if s.mode in ('fail', 'extra_rep') and len(hit):
        t_lo, t_hi = t0, t1

        def in_slice(rows):
            Xn = rows.merge(C['O'][['order_id', 'token_id', 'merchant', 'kind', 'amount', 'created_at', 'flow']],
                            on='order_id', how='left').merge(
                C['T'][['token_id', 'cohort', 'bank', 'app', 'registered_at', 'reg_flow', 'amount_type',
                        'notif_ref_format']], on='token_id', how='left')
            for c in ('merchant', 'bank', 'app'):
                Xn[c] = Xn[c].astype(str)
            m = slice_mask(Xn, s.sl, salt, d0, first_att).to_numpy().copy()
            m &= ((Xn.attempted_at >= t_lo) & (Xn.attempted_at < t_hi)).to_numpy()
            if s.mode == 'extra_rep' and not mut.get('paid_rep'):
                return np.ones(len(rows), bool)          # re-presentments keep their usual (customer) reason
            return m & (u_of(rows.payment_id, salt + 'hit') < s.share)

        pids = set(P.loc[hit, 'payment_id'])
        touched |= follow_ups(C, pids, in_slice, salt, p_ok=.14 if s.mode == 'extra_rep' else 1.0)
        P = C['P']
        hit = P.index[P.payment_id.isin(pids) | (P.payment_id.str.endswith('n') & (P.status == 'failed')
                                                 & P.raw_response.eq(s.fail[3] if s.fail else ''))]

    # ---- edits made after the failure (they depend on which payments were hit) -------------------------
    if 'token_cancel' in mut:
        hp = P.loc[hit]
        oc = O.set_index('order_id').created_at
        at = hp.order_id.map(oc) - td(10 + 30 * u_of(hp.payment_id, salt + 'tc'), unit='D')
        C['E'] = add_rows(C['E'], [dict(token_id=t, merchant=m, event='token.cancelled', at=a, webhook_at=a + pd.Timedelta(seconds=30))
                                   for t, m, a in zip(hp.order_id.map(O.set_index('order_id').token_id), ['M1'] * len(hp), at)])
    if mut.get('token_pause') or mut.get('token_pause_late'):
        hp = P.loc[hit]
        tok = hp.order_id.map(O.set_index('order_id').token_id)
        at = hp.attempted_at - td(1 + 19 * u_of(hp.payment_id, salt + 'tp'), unit='h')
        wh = (hp.attempted_at + td(30 + 20 * u_of(hp.payment_id, salt + 'tpl'), unit='h')
              if mut.get('token_pause_late') else at + pd.Timedelta(seconds=40))
        mer = hp.order_id.map(O.set_index('order_id').merchant)
        C['E'] = add_rows(C['E'], [dict(token_id=t, merchant=m, event='token.paused', at=a, webhook_at=w)
                                   for t, m, a, w in zip(tok, mer, at, wh)])

    if touched or len(hit):
        refresh_orders(C, touched | set(P.loc[P.index.intersection(hit), 'order_id']))

    # ---- network aggregates (what other merchants on Razorpay saw) -------------------------------------
    if s.net and s.fail:
        n = C['N']
        m = (n.bucket_start >= t0) & (n.bucket_start < t1) & (n.outcome == 'success')
        for key in ('bank', 'app'):
            if key in s.sl:
                v = s.sl[key]
                m &= n[key].astype(str).isin(v if isinstance(v, (tuple, list)) else [v])
        moved = (n.loc[m, 'attempts'] * s.share).round().astype(int)
        n.loc[m, 'attempts'] -= moved
        add = n.loc[m].copy()
        add['attempts'] = moved
        add['outcome'] = s.fail[0] or s.fail[3]
        C['N'] = pd.concat([n, add[add.attempts > 0]], ignore_index=True)

    # ---- evidence rows -------------------------------------------------------------------------------
    fmt = lambda txt: txt.replace('{d0}', day_ts(d0).strftime('%d %b').lstrip('0'))
    for e in s.ev:
        if e[0] == 'dt':
            _, inst, sev, b, en, sched = e
            itype = 'bank' if inst.startswith('Bank') else 'psp'
            C['D'] = add_rows(C['D'], [dict(id=f'down_{tid}_{variant}', method='upi', instrument_type=itype, instrument=inst,
                                            severity=sev, scheduled=sched, status='resolved', begin=day_ts(d0, b),
                                            end=day_ts(d0, en), started_webhook_at=day_ts(d0, b),
                                            resolved_webhook_at=day_ts(d0, en))])
        elif e[0] == 'inbox':
            _, off, hm, snd, sub, body = e
            C['IN'] = add_rows(C['IN'], [dict(id=f'X{tid[1:]}{variant}{len(C["IN"])}', at=day_ts(d0 + off, hm), sender=snd,
                                              subject=sub, body=fmt(body), kind='mail')])
        elif e[0] == 'ops':
            _, off, hm, system, mer, detail, cnt = e
            C['ops'] = add_rows(C['ops'], [dict(at=day_ts(d0 + off, hm), system=system, merchant=mer, detail=detail,
                                                count=int(round(cnt * C['scale'])))])

    truth = dict(tid=tid, variant=variant, d0=d0, t0=t0, t1=t1, spec=s,
                 slice_ids=set(P.loc[sel.reindex(P.index, fill_value=False), 'payment_id']),
                 hit_ids=set(P.loc[P.index.intersection(hit), 'payment_id']),
                 **C.pop('truth_extra', {}))
    C['days'] = (d0 - 9, d0 + 1)
    return Case(data=C, truth=truth)

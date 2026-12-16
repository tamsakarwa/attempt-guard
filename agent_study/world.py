"""Load a generated month once, with typed columns, and cut per-case windows from it.

The month is read from data/normal_<scale>pct (built by sim_normal.py) and cached as a pickle next to
it, so later runs load in seconds. Nothing here knows about faults or labels.
"""
import os
import pickle

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DAY1 = pd.Timestamp('2026-11-01')          # Day 1 = 1 Nov 2026 (SPEC Section 1)
BANKS, APPS, MERCHANTS = list('ABCDEFGH'), list('PQRS'), ['M1', 'M2', 'M3']
FLOW = {'M1': 'coupled', 'M2': 'coupled', 'M3': 'decoupled'}
GAP_H = {'M1': 3, 'M2': 1, 'M3': 24}       # retry template gap in hours
RETRIES = {'M1': 3, 'M2': 2, 'M3': 3}
PIN_FREE_CAP = {'M1': 15_000, 'M2': 100_000, 'M3': 15_000}


def day_ts(d, hm='00:00'):
    """Timestamp for Day d (Day 1 = 1 Nov) at HH:MM."""
    h, m = map(int, hm.split(':'))
    return DAY1 + pd.Timedelta(days=d - 1, hours=h, minutes=m)


def day_of(ts):
    return ((pd.to_datetime(ts) - DAY1) // pd.Timedelta(days=1)) + 1


def data_dir(scale):
    return os.path.join(HERE, 'data', f'normal_{int(round(scale * 100))}pct')


def _stable_u(ids, salt):
    """A uniform number per id that never depends on row order (used to pick slice subsets)."""
    h = pd.util.hash_pandas_object(pd.Series(ids, dtype=str) + salt, index=False).to_numpy()
    return (h % 1_000_003) / 1_000_003


def load(scale=1.0, refresh=False):
    d = data_dir(scale)
    cache = os.path.join(d, 'world.pkl')
    if os.path.exists(cache) and not refresh and os.path.getmtime(cache) > os.path.getmtime(os.path.join(d, 'summary.json')):
        with open(cache, 'rb') as fh:
            return pickle.load(fh)
    rd = lambda n, **k: pd.read_csv(os.path.join(d, n), low_memory=False, **k)
    T = rd('tokens.csv.gz', parse_dates=['registered_at'])
    O = rd('orders.csv.gz', parse_dates=['created_at', 'pdn_sent_at', 'pdn_at', 'pdn_webhook_at', 'paid_at', 'due_date'])
    P = rd('payments.csv.gz', parse_dates=['attempted_at', 'responded_at', 'webhook_at'])
    E = rd('token_events.csv.gz', parse_dates=['at', 'webhook_at'])
    N = rd('network_agg.csv.gz', parse_dates=['bucket_start'])
    D = rd('downtimes.csv', parse_dates=['begin', 'end', 'started_webhook_at', 'resolved_webhook_at'])
    IN = rd('inbox.csv', parse_dates=['at'])
    L = rd('latent.csv.gz')
    # columns the fault templates need; every token and order has them, so their presence gives nothing away
    T['updated_at'] = T['registered_at']
    T['campaign'] = np.where(_stable_u(T.token_id, 'camp') < .15, 'paid_ads', 'organic')
    T['device_fp'] = 'dev_' + pd.Series(pd.util.hash_pandas_object(T.token_id, index=False) % 10**9).astype(str).str.zfill(9)
    O['pdn_amount'] = O['amount']
    O['pdn_debit_date'] = O['due_date']
    P['payee_psp'] = 'PSP1'
    P['late_status'], P['late_at'] = pd.Series(np.nan, dtype=object), pd.NaT
    N['loaded_at'] = N['bucket_start'] + pd.Timedelta(minutes=16)
    for df, cols in ((T, ['merchant', 'cohort', 'bank', 'app', 'notif_ref_format', 'reg_flow', 'amount_type', 'campaign']),
                     (O, ['merchant', 'kind', 'flow', 'pdn_by', 'pdn_status', 'status']),
                     (P, ['status', 'error_code', 'error_source', 'error_step', 'error_reason', 'webhook_event', 'payee_psp']),
                     (N, ['bank', 'app', 'outcome'])):
        for c in cols:
            df[c] = df[c].astype('category')
    W = dict(T=T, O=O, P=P, E=E, N=N, D=D, IN=IN, L=L, scale=scale)
    with open(cache, 'wb') as fh:
        pickle.dump(W, fh, protocol=pickle.HIGHEST_PROTOCOL)
    return W


def window(W, d_lo, d_hi):
    """Copies of every table cut to Days d_lo..d_hi (by event time), with payments joined to their
    order and token so each payment row carries merchant, bank, app, cohort, amount and so on."""
    lo, hi = day_ts(d_lo), day_ts(d_hi + 1)
    O = W['O'][(W['O'].created_at < hi) & (W['O'].due_date >= lo - pd.Timedelta(days=1))].copy()
    P = W['P'][(W['P'].attempted_at >= lo) & (W['P'].attempted_at < hi)].copy()
    T = W['T'][W['T'].token_id.isin(O.token_id)].copy()
    E = W['E'][W['E'].token_id.isin(T.token_id)].copy()
    N = W['N'][(W['N'].bucket_start >= lo) & (W['N'].bucket_start < hi)].copy()
    return dict(T=T, O=O, P=P, E=E, N=N, D=W['D'].copy(), IN=W['IN'].copy(), ops=pd.DataFrame(
        columns=['at', 'system', 'merchant', 'detail', 'count']), scale=W['scale'], days=(d_lo, d_hi))


def joined(C):
    """Payments with order and token fields (computed on demand; tables may have been edited)."""
    oc = ['order_id', 'token_id', 'merchant', 'kind', 'rep_no', 'parent_order_id', 'amount', 'due_date', 'flow',
          'pdn_by', 'created_at', 'pdn_sent_at', 'pdn_status', 'pdn_at', 'pdn_amount', 'pdn_debit_date']
    tc = ['token_id', 'customer_id', 'cohort', 'bank', 'app', 'umn', 'notif_ref_format', 'registered_at', 'reg_flow',
          'amount_type', 'max_amount', 'rule_day', 'updated_at', 'campaign', 'device_fp']
    X = C['P'].merge(C['O'][oc], on='order_id', how='left').merge(C['T'][tc], on='token_id', how='left')
    for c in ('merchant', 'bank', 'app'):
        X[c] = X[c].astype(str)
    return X

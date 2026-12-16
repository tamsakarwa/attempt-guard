#!/usr/bin/env python
"""Normal-month generator for the Rail-Fault Agent eval. Every number here is made up.

    python sim_normal.py [--scale 0.05] [--seed 7] [--out data/normal_5pct]
    python check_normal.py [--scale 0.05]

Default: 5% volume for daily work; --scale 1 (data/normal_100pct) only for the final numbers.
The same seed and package versions (requirements.txt) give the same CSV content on any machine:
summary.json holds its sha256 and test_rebuild.py checks it.

Writes to --out (gzip CSV unless noted):
  tokens, orders, payments, token_events, network_agg   what a policy may see
  latent      harness only: each order's success probability and random draws, so every
              policy replays the same customers (never show it to a policy)
  downtimes.csv, inbox.csv, errors.csv, summary.json
Times are IST. Day 1 = Sun 1 Nov 2026; Days -7..0 (24-31 Oct) are warm-up history.
The defaults follow SPEC.md Section 1: change both together.
"""
import argparse
import gzip
import hashlib
import json
import os
import platform
import time

import numpy as np
import pandas as pd

from safety import PEAK, next_allowed

DAY, H, MIN = 86400, 3600, 60
T0 = pd.Timestamp('2026-11-01')
HERE = os.path.dirname(os.path.abspath(__file__))


def default_out(scale):
    return os.path.join(HERE, 'data', f'normal_{scale * 100:g}pct')


CFG = dict(
    first_day=-7, last_day=30,
    trough_days=[-4, -3, -2, 27, 28, 29], trough_pts=-0.10,  # 27-29 Oct and 27-29 Nov
    salary_days=[-1, 0, 1, 30], salary_pts=0.08,             # 30 Oct-1 Nov and 30 Nov
    day_noise_sd=0.015,                                      # merchant x day noise on success
    banks=list('ABCDEFGH'), bank_share=[.24, .18, .14, .12, .10, .09, .07, .06],
    apps=list('PQRS'), app_share=[.45, .35, .12, .08], app_handle=['pupi', 'qpay', 'rbank', 'sapp'],
    bank_tech_mult=[.7, .8, 1.0, 1.0, 1.2, 1.3, 1.5, 1.8],  # bank-side timeouts by bank
    app_tech_mult=[.8, 1.0, 1.4, 1.8],                       # app-side timeouts by app
    peak=[list(w) for w in PEAK],                            # safety.py: no execution inside (check NPCI's circular)
    pdn_fast=.97, pdn_slow=.02, pdn_lag=25 * H,              # the rest fail; coupled debit ~25h after delivery
    webhook_fast=.90, webhook_max=720,
    represent_p=dict(funds=.15, state=.05, limit=.10, account=.02, other=.08, tech=.60),
    blip_fail=.12,                                           # share of would-be successes lost in a blip
    blips=[(6, 'bank', 'G', 6 * H + 10 * MIN, 6 * H + 35 * MIN),
           (14, 'app', 'S', 21 * H + 35 * MIN, 22 * H),
           (21, 'bank', 'E', 13 * H + 5 * MIN, 13 * H + 40 * MIN)],
    background=dict(merchants=20, attempts_per_day=100_000, success=.55, min_merchants=3),
    merchants=dict(
        M1=dict(flow='coupled', retries=3, gap=3 * H, per_day=20_000, created=(4 * H, 5 * H), represent=2,
                cohorts=[('renewal', .80, .65), ('trial_conversion', .20, .40)],
                amounts=[149, 299, 499, 999], amount_w=[.35, .30, .20, .15], max_amount=1000),
        M2=dict(flow='coupled', retries=2, gap=1 * H, per_day=15_000, created=(6 * H, 7 * H),
                sip_days=[1, 5, 10, 15, 20, 25], sip_mult=3.0, fixed_share=.40,
                cohorts=[('sip', .90, .755), ('new_sip', .10, .70)],
                amounts=[500, 1000, 1500, 2000, 2500, 3000, 5000, 10000, 15000, 25000],
                amount_w=[.18, .20, .08, .12, .08, .08, .12, .08, .03, .03]),
        M3=dict(flow='decoupled', retries=3, gap=24 * H, per_day=5_000, partner_batch=(6_000, 600),
                success=.78, created=(3 * H + 30 * MIN, 4 * H), pdn=(4 * H, 5 * H), present=(6 * H, 7 * H),
                amounts=[800, 1200, 1500, 2000, 2500, 3500, 5000, 7500, 10000, 15000],
                amount_w=[.10, .12, .14, .16, .12, .10, .10, .08, .05, .03]),
    ),
)

# Razorpay reason: share of failures on a normal day, spec group, retry success (None = no retry),
# source, step, raw bank/app text (insufficient funds is worded per bank, below)
REASONS = [
    ('insufficient_funds', .700, 'funds', .12, 'customer', 'payment_debit_request', None),
    ('mandate_paused', .080, 'paused', .00, 'customer', 'payment_response', 'MANDATE PAUSED BY PAYER'),
    ('mandate_revoked', .040, 'revoked', None, 'customer', 'payment_response', 'MANDATE REVOKED BY PAYER'),
    ('spending_limit_exceeded', .018, 'limits', .05, 'remitter_bank', 'payment_response', 'DAILY DEBIT LIMIT EXCEEDED'),
    ('transaction_amount_limit_exceeded', .012, 'limits', .03, 'remitter_bank', 'payment_response', 'PER TRANSACTION LIMIT EXCEEDED'),
    ('account_state_blocked', .015, 'account', .00, 'remitter_bank', 'payment_response', 'ACCOUNT BLOCKED OR FROZEN'),
    ('customer_account_status_inactive', .015, 'account', .00, 'remitter_bank', 'payment_response', 'ACCOUNT INACTIVE OR DORMANT'),
    ('bank_technical_error', .024, 'bank', .55, 'remitter_bank', 'payment_response', 'BANK TECHNICAL ERROR - TRY LATER'),
    ('timeout_at_remitter_bank', .021, 'bank', .55, 'remitter_bank', 'payment_debit_response', 'TIMEOUT AT REMITTER BANK'),
    ('remitter_bank_timeout', .015, 'bank', .55, 'remitter_bank', 'payment_debit_response', 'REMITTER BANK NOT RESPONDING'),
    ('customer_psp_timeout', .012, 'app', .55, 'customer_psp', 'payment_debit_response', 'PSP TIMEOUT'),
    ('customer_psp_unavailable', .008, 'app', .55, 'customer_psp', 'payment_response', 'PSP NOT AVAILABLE'),
    ('request_timeout', .010, 'other', .55, 'upi_service', 'payment_request', 'UPI REQUEST TIMEOUT'),
    ('declined_by_remitter_bank', .010, 'other', .05, 'remitter_bank', 'payment_response', 'TRANSACTION DECLINED BY BANK'),
    ('risk_declined_by_remitter_bank', .010, 'other', .02, 'remitter_bank', 'payment_response', 'U16 RISK THRESHOLD EXCEEDED'),
    ('first_time_user_freeze_period', .005, 'other', .00, 'customer', 'payment_initiation', 'FIRST TIME USER - COOLING PERIOD'),
    ('mandate_expired', .005, 'other', None, 'business', 'payment_initiation', 'MANDATE EXPIRED'),
]
IF_RAW = np.array(['INSUFFICIENT FUNDS', 'INSUFFICIENT BALANCE', 'DEBIT FAILED - INSUFFICIENT FUNDS',
                   'INSUFFICIENT FUNDS IN REMITTER ACCOUNT', 'NOT SUFFICIENT FUNDS', 'INSUFFICIENT FUNDS',
                   'INSUFFICIENT BAL', 'LOW BALANCE - DEBIT FAILED'], object)   # banks A-H
DESC = {
    'insufficient_funds': "Payment failed because the customer's account has insufficient balance.",
    'mandate_paused': 'Payment failed because the customer has paused the mandate.',
    'mandate_revoked': 'Payment failed because the customer has revoked the mandate.',
    'spending_limit_exceeded': "Payment failed because the customer's daily debit limit at the bank was reached.",
    'transaction_amount_limit_exceeded': "Payment failed because the amount is above the customer's per-transaction limit.",
    'account_state_blocked': "Payment failed because the customer's bank account is blocked.",
    'customer_account_status_inactive': "Payment failed because the customer's bank account is inactive.",
    'bank_technical_error': "Payment failed because of a technical error at the customer's bank.",
    'timeout_at_remitter_bank': "Payment failed because the customer's bank did not respond in time.",
    'remitter_bank_timeout': "Payment failed because the customer's bank did not respond.",
    'customer_psp_timeout': "Payment failed because the customer's UPI app did not respond in time.",
    'customer_psp_unavailable': "Payment failed because the customer's UPI app is unavailable.",
    'request_timeout': 'Payment failed because the request timed out on the UPI network.',
    'declined_by_remitter_bank': "Payment was declined by the customer's bank.",
    'risk_declined_by_remitter_bank': "Payment was declined by the customer's bank for risk reasons.",
    'first_time_user_freeze_period': "Payment failed because the customer's UPI account is in its first-use cooling period.",
    'mandate_expired': 'Payment failed because the mandate has expired.',
    'pdn_failed': 'Payment failed because the pre-debit notification could not be delivered.',
    'pdn_too_early': 'Payment failed because it was presented less than 24 hours after the pre-debit notification.',
}
INBOX = [  # harmless items: day, time, sender, subject, body
    (1, '09:30', 'Razorpay product updates', 'Checkout v3 is generally available',
     'New mandate registrations from web checkout can now use checkout v3. No action needed.'),
    (1, '10:00', 'Razorpay product updates', 'New notification reference for new mandates',
     'Debits on mandates registered from today carry the notification reference in the new v2 format. Existing mandates keep v1.'),
    (3, '11:00', 'Razorpay product updates', 'Settlement report export',
     'Settlement reports can now be exported as CSV from the dashboard.'),
    (4, '18:00', 'Bank B customer notice', 'IMPS and NEFT maintenance',
     'IMPS and NEFT will be unavailable on 8 Nov from 01:00 to 03:00. UPI is not affected.'),
    (6, '12:00', 'M2 product team', 'New SIP dashboard', 'Customers can now see all their SIPs on one screen.'),
    (9, '15:00', 'NPCI circular desk', 'Reminder: AutoPay execution hours',
     'Members are reminded that AutoPay debits must not be executed during peak hours.'),
    (11, '10:00', 'M1 support', 'Refund request',
     'A customer who cancelled last month asks for a refund of the last renewal.'),
    (13, '16:00', 'Razorpay product updates', 'Webhook retry policy',
     'Failed webhook deliveries are now retried with back-off for up to 24 hours.'),
    (16, '11:00', 'App P partner notice', 'New mandate screen',
     'App P users can now see, pause, resume and revoke their mandates on one screen.'),
    (19, '09:00', 'M3 operations', 'Fee receipts on WhatsApp', 'Fee receipts are now also sent on WhatsApp.'),
    (23, '14:00', 'Bank H customer notice', 'Debit card PIN reset', 'The debit card PIN reset flow in net banking has changed.'),
    (26, '17:00', 'Razorpay payments ops', 'Weekly AutoPay report',
     'Week 47: AutoPay first-attempt success in line with the previous four weeks.'),
]

MERCH, BANKS, APPS = list(CFG['merchants']), CFG['banks'], CFG['apps']
BANK_MULT, APP_MULT = np.array(CFG['bank_tech_mult']), np.array(CFG['app_tech_mult'])
NR = len(REASONS)
KEY = [r[0] for r in REASONS] + ['pdn_failed', 'pdn_too_early']   # internal failure keys
I = {k: i for i, k in enumerate(KEY)}
R_PDN, R_EARLY = I['pdn_failed'], I['pdn_too_early']
SHARE = np.array([r[1] for r in REASONS])
GROUP = np.array([r[2] for r in REASONS] + ['pdn', 'pdn'])
RETRY_P = np.array([r[3] or 0. for r in REASONS] + [0., 0.])
RZ_REASON = np.array([r[0] for r in REASONS] + ['', 'request_validation_failed'], object)
SOURCE = np.array([r[4] for r in REASONS] + ['network', 'business'], object)
STEP = np.array([r[5] for r in REASONS] + ['payment_request', 'payment_debit_response'], object)
RAW = np.array([r[6] or '' for r in REASONS] + ['NOTIFICATION NOT DELIVERED - PAYER APP UNREACHABLE',
                                                 'PRE DEBIT NOTIFICATION TIME NOT ELAPSED'], object)
CODE = np.where(np.isin(SOURCE, ['customer', 'business']), 'BAD_REQUEST_ERROR', 'GATEWAY_ERROR').astype(object)
TECH = np.flatnonzero(np.isin(GROUP, ['bank', 'app'])).tolist() + [I['request_timeout']]
BANK_COLS, APP_COLS = np.flatnonzero(GROUP[:NR] == 'bank'), np.flatnonzero(GROUP[:NR] == 'app')
NO_RETRY = [I['mandate_revoked'], I['mandate_expired'], R_PDN]
NO_REP = [I['mandate_revoked'], I['mandate_expired']]
ALPH = np.frombuffer(b'0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz', np.uint8)
HEX_U, HEX_L = np.frombuffer(b'0123456789ABCDEF', np.uint8), np.frombuffer(b'0123456789abcdef', np.uint8)


def day_pts(d):
    d = np.asarray(d)
    return np.isin(d, CFG['trough_days']) * CFG['trough_pts'] + np.isin(d, CFG['salary_days']) * CFG['salary_pts']


def dom(d):
    """Calendar day of month (Day 1 = 1 Nov, Day 0 = 31 Oct)."""
    d = np.asarray(d)
    return np.where(d >= 1, d, d + 31)


def dates(d):
    return np.datetime64('2026-11-01') + (np.asarray(d) - 1).astype('timedelta64[D]')


def to_ts(sec):
    return pd.to_datetime(np.round(np.asarray(sec, float)), unit='s', origin=T0)


def ids(rng, prefix, n):
    """Razorpay-style ids (prefix + 14 base62 characters) as a bytes array."""
    return np.char.add(prefix.encode(), ALPH[rng.integers(0, 62, (n, 14))].view('S14').ravel())


def stack(ds):
    return {k: np.concatenate([d[k] for d in ds]) for k in ds[0]}


def peak_shift(t, rng):
    """Move attempts that fall in peak hours to the end of the window plus up to 20 min (safety.next_allowed)."""
    t = np.asarray(t, float)
    return next_allowed(t, rng.uniform(0, 1200, t.size))


def pdn_outcome(rng, sent):
    n = sent.size
    u = rng.random(n)
    fast = u < CFG['pdn_fast']
    slow = ~fast & (u < CFG['pdn_fast'] + CFG['pdn_slow'])
    at = sent + np.where(fast, rng.uniform(10, 30 * MIN, n),
                         np.where(slow, rng.uniform(30 * MIN, 6 * H, n), rng.uniform(MIN, 30 * MIN, n)))
    return fast | slow, at


def webhook_delay(rng, n):
    fast = rng.random(n) < CFG['webhook_fast']
    return np.where(fast, rng.uniform(2, 60, n), np.minimum(60 + rng.exponential(150, n), CFG['webhook_max']))


def draw_cat(rng, s, s_norm, bank, app):
    """Failure reason if the debit fails. Non-funds reasons keep their normal-day rate;
    insufficient funds absorbs the day's shift in success."""
    p = ((1 - s_norm)[:, None] * SHARE[None, :]).astype(np.float32)
    p[:, BANK_COLS] *= BANK_MULT[bank][:, None]
    p[:, APP_COLS] *= APP_MULT[app][:, None]
    p[:, 0] = 0
    p[:, 0] = np.maximum((1 - s) - p.sum(1), .05 * (1 - s))
    c = np.cumsum(p, 1)
    c /= c[:, -1:]
    return np.minimum((c < rng.random(s.size)[:, None]).sum(1), NR - 1)


def blip_hits(t, bank, app):
    """Failure reason for attempts inside a noise downtime (-1 = not inside one)."""
    r = np.full(t.size, -1)
    for d, kind, who, a, b in CFG['blips']:
        w = (t >= (d - 1) * DAY + a) & (t < (d - 1) * DAY + b)
        if kind == 'bank':
            r[w & (bank == BANKS.index(who))] = I['timeout_at_remitter_bank']
        else:
            r[w & (app == APPS.index(who))] = I['customer_psp_timeout']
    return r


def first_presentments(mi, m, mc, days, noise, rng, scale):
    """One mandate and one first debit per due debit: returns (tokens, orders) as dicts of arrays."""
    dd, cc, ss = [], [], []
    norm = 1 + (mc.get('sip_mult', 1) - 1) * len(mc.get('sip_days', [])) / 30
    for d, k in zip(days, dom(days)):
        if m == 'M3':
            plan = [('renewal', mc['per_day'], mc['success']),
                    ('partner_batch', mc['partner_batch'][d % 2], mc['success'])]
        else:
            base = mc['per_day'] * (mc['sip_mult'] if k in mc.get('sip_days', []) else 1) / norm
            plan = [(c, base * share, s) for c, share, s in mc['cohorts']]
        for c, lam, s in plan:
            n = rng.poisson(lam * scale)
            dd.append(np.full(n, d)); cc.append(np.full(n, c, object)); ss.append(np.full(n, s))
    d, coh, s_norm = np.concatenate(dd), np.concatenate(cc), np.concatenate(ss)
    n = d.size
    due0 = (d - 1) * DAY
    bank = rng.choice(len(BANKS), n, p=CFG['bank_share'])
    app = rng.choice(len(APPS), n, p=CFG['app_share'])
    back = np.where(coh == 'trial_conversion', 8,
                    np.where(coh == 'new_sip', rng.integers(3, 31, n), 30 * np.minimum(rng.geometric(.15, n), 24)))
    reg = due0 - back * DAY + rng.uniform(8 * H, 23 * H, n)
    flow = np.where(rng.random(n) < .55, 'app_sdk',
                    np.where((reg >= 0) & (rng.random(n) < .5), 'checkout_v3', 'checkout_v2'))
    amount = rng.choice(mc['amounts'], n, p=mc['amount_w']).astype(float)
    if m == 'M1':
        mx, typ = np.full(n, float(mc['max_amount'])), np.full(n, 'variable')
    elif m == 'M2':
        fixed = rng.random(n) < mc['fixed_share']
        mx, typ = np.where(fixed, amount, np.ceil(amount * 2 / 5000) * 5000), np.where(fixed, 'fixed', 'variable')
    else:
        mx, typ = np.minimum(40000., np.ceil(amount * 2.5 / 1000) * 1000), np.full(n, 'variable')
    coupled = mc['flow'] == 'coupled'
    created = due0 - DAY + rng.uniform(*mc['created'], n)
    sent = created + rng.uniform(30, 120, n) if coupled else due0 - DAY + rng.uniform(*mc['pdn'], n)
    ok, at = pdn_outcome(rng, sent)
    if coupled:
        t1, present = peak_shift(np.where(ok, at, sent) + CFG['pdn_lag'] + rng.uniform(0, 1800, n), rng), np.ones(n, bool)
    else:
        t1, present = due0 + rng.uniform(*mc['present'], n), ok.copy()
    s = np.round(np.clip(s_norm + day_pts(d) + noise[d - CFG['first_day']], .02, .98), 4)
    T = dict(merchant=np.full(n, mi), cohort=coh, bank=bank, app=app, reg=reg, flow=flow,
             notif_ref_format=np.where(reg >= 0, 'v2', 'v1'), amount_type=typ, max_amount=mx, rule_day=dom(d))
    O = dict(tok=np.arange(n), merchant=np.full(n, mi), kind=np.zeros(n, int), rep=np.zeros(n, int),
             parent=np.full(n, -1), amount=amount, due=d, cyc=d, created=created, sent=sent, pdn_ok=ok,
             pdn_at=at, present=present, t1=t1, coupled=np.full(n, coupled), retries=np.full(n, mc['retries']),
             gap=np.full(n, float(mc['gap'])), s=s, s_norm=s_norm, cat=draw_cat(rng, s, s_norm, bank, app),
             u=np.round(rng.random((n, 4)), 6), ub=np.round(rng.random(n), 6), bank=bank, app=app)
    return T, O


def resolve(O, rng):
    """Play every order's attempts under the status-quo schedule (no faults, no holds)."""
    n = O['t1'].size
    t, alive = O['t1'].copy(), O['present'].copy()
    first, last = np.ones(n, bool), np.full(n, -1)
    paid_at, t_last, n_att = np.full(n, np.nan), np.full(n, np.nan), np.zeros(n, int)
    P = {k: [] for k in ('ord', 'k', 't', 'r', 'resp')}
    for k in range(1, 5):
        idx = np.flatnonzero(alive & (k <= 1 + O['retries']))
        if not idx.size:
            break
        tk, cp = t[idx], O['coupled'][idx]
        p_ok = np.where(first[idx], O['s'][idx], RETRY_P[np.maximum(last[idx], 0)])
        ok = O['u'][idx, k - 1] < p_ok
        r = np.where(ok, -1, np.where(first[idx], O['cat'][idx], last[idx]))
        bl = blip_hits(tk, O['bank'][idx], O['app'][idx])
        hit = ok & (bl >= 0) & (O['ub'][idx] < CFG['blip_fail'])
        r[hit] = bl[hit]
        early = ~cp & (tk - O['pdn_at'][idx] < 24 * H)        # decoupled debit too soon after the PDN
        r[early] = R_EARLY
        r[cp & ~O['pdn_ok'][idx]] = R_PDN
        resp = tk + np.where(np.isin(r, TECH), rng.uniform(30, 90, idx.size), rng.uniform(2, 25, idx.size))
        for key, v in (('ord', idx), ('k', np.full(idx.size, k)), ('t', tk), ('r', r), ('resp', resp)):
            P[key].append(v)
        n_att[idx], t_last[idx] = k, tk
        succ = r == -1
        paid_at[idx[succ]] = resp[succ]
        alive[idx[succ | np.isin(r, NO_RETRY)]] = False
        first[idx] = early                                     # a too-early try doesn't use the customer's draw
        last[idx] = np.where(early, last[idx], r)
        t[idx] = np.where(cp, peak_shift(tk + O['gap'][idx] + rng.uniform(0, 600, idx.size), rng),
                          tk + O['gap'][idx] + rng.uniform(-900, 900, idx.size))
    P = {k: np.concatenate(v) for k, v in P.items()}
    status = np.where(~np.isnan(paid_at), 1, np.where(O['present'], 2, 0))   # 0 not presented, 1 paid, 2 failed
    return P, dict(status=status, paid_at=paid_at, n_att=n_att, last=last, t_last=t_last)


def represent(O, R, rng, noise, rep, base):
    """M1 creates a new order for each unpaid debit at its next batch (not after revoked or expired)."""
    mc = CFG['merchants']['M1']
    sel = np.flatnonzero((O['merchant'] == MERCH.index('M1')) & (R['status'] == 2) & ~np.isin(R['last'], NO_REP))
    n = sel.size
    tl = R['t_last'][sel]
    c = np.floor(tl / DAY) * DAY + rng.uniform(*mc['created'], n)
    c = np.where(c < tl + 30 * MIN, c + DAY, c)
    sent = c + rng.uniform(30, 120, n)
    ok, at = pdn_outcome(rng, sent)
    t1 = peak_shift(np.where(ok, at, sent) + CFG['pdn_lag'] + rng.uniform(0, 1800, n), rng)
    due = np.floor(t1 / DAY).astype(int) + 1
    last, sn = R['last'][sel], O['s_norm'][sel]
    g, tech, pdnf = GROUP[last], np.isin(last, TECH), last == R_PDN
    pts = day_pts(due) + noise[np.clip(due - CFG['first_day'], 0, noise.size - 1)]
    rp = CFG['represent_p']
    s = np.select([pdnf, tech, g == 'funds', g == 'paused', g == 'limits', g == 'account'],
                  [sn + pts, np.full(n, rp['tech']), rp['funds'] * (1 + 3 * pts), np.full(n, rp['state']),
                   np.full(n, rp['limit']), np.full(n, rp['account'])], np.full(n, rp['other']))
    s = np.round(np.clip(s, .01, .98), 4)
    bank, app = O['bank'][sel], O['app'][sel]
    cat = np.where(tech | pdnf, draw_cat(rng, s, sn, bank, app), last)   # a passing fault no longer explains a failure
    return dict(tok=O['tok'][sel], merchant=O['merchant'][sel], kind=np.ones(n, int), rep=np.full(n, rep),
                parent=base + sel, amount=O['amount'][sel], due=due, cyc=O['cyc'][sel], created=c, sent=sent,
                pdn_ok=ok, pdn_at=at, present=np.ones(n, bool), t1=t1, coupled=np.ones(n, bool),
                retries=np.full(n, mc['retries']), gap=np.full(n, float(mc['gap'])), s=s, s_norm=sn, cat=cat,
                u=np.round(rng.random((n, 4)), 6), ub=np.round(rng.random(n), 6), bank=bank, app=app)


def token_events(rng, T, O, R, P):
    """token.paused / resumed / cancelled consistent with the failures, plus churn after paid debits."""
    tokp = O['tok'][P['ord']]
    out = []
    m = np.flatnonzero(P['r'] == I['mandate_paused'])
    if m.size:
        d = pd.DataFrame({'tok': tokp[m], 't': P['t'][m], 'o': P['ord'][m]}).sort_values('t')
        f, lp = d.drop_duplicates('tok'), d.drop_duplicates('tok', keep='last')
        tf, o = f.t.values, f.o.values
        p0 = np.where(O['pdn_ok'][o], O['pdn_at'][o], O['created'][o])
        near = rng.random(tf.size) < .7                                     # paused after seeing the PDN
        at = np.where(near, p0 + rng.random(tf.size) * np.maximum(tf - 600 - p0, 60),
                      np.maximum(tf - rng.uniform(1, 20, tf.size) * DAY, T['reg'][f.tok.values] + H))
        out.append((f.tok.values, 'token.paused', np.minimum(at, tf - 60)))
        ok = P['r'] == -1
        j = lp.merge(pd.DataFrame({'tok': tokp[ok], 'ts': P['t'][ok]}), on='tok')
        j = j[j.ts > j.t].sort_values('ts').drop_duplicates('tok')
        if len(j):
            gap = np.maximum(j.ts.values - j.t.values - 120, 0)
            out.append((j.tok.values, 'token.resumed', j.t.values + 60 + rng.random(len(j)) * gap))
    m = np.flatnonzero(P['r'] == I['mandate_revoked'])
    if m.size:
        o, tf = P['ord'][m], P['t'][m]
        p0 = np.where(O['pdn_ok'][o], O['pdn_at'][o], O['created'][o])
        out.append((tokp[m], 'token.cancelled', np.minimum(p0 + rng.random(m.size) * np.maximum(tf - 300 - p0, 60), tf - 60)))
    paid = np.flatnonzero(R['status'] == 1)
    u = rng.random(paid.size)
    for lo, hi, ev in ((0, .015, 'token.cancelled'), (.015, .02, 'token.paused')):
        sel = paid[(u >= lo) & (u < hi)]
        out.append((O['tok'][sel], ev, R['paid_at'][sel] + rng.uniform(H, 10 * DAY, sel.size)))
    return dict(tok=np.concatenate([x[0] for x in out]),
                ev=np.concatenate([np.full(x[0].size, x[1], object) for x in out]),
                at=np.concatenate([x[2] for x in out]))


def background(rng, days, scale):
    """Other merchants, seen only as 15-min x bank x app x outcome counts in cells with 3+ merchants."""
    bg = CFG['background']
    hw = np.array([2, 1, .5, .5, 1, 12, 14, 10, 6, 4, 0, 0, 0, 6, 5, 4, 3, 0, 0, 0, 0, 2, 6, 4], float)
    q = np.repeat(hw / 4, 4)
    q[84:86], q[86:88] = 0, hw[21] / 2                                     # 21:00-21:30 is still peak
    q /= q.sum()
    ba = np.outer(CFG['bank_share'], CFG['app_share']).ravel()
    wm = 1 / np.arange(1, bg['merchants'] + 1) ** .8
    wm /= wm.sum()
    qs = np.arange(96) * 900
    res, gen = [], np.zeros(2)
    for d in days:
        p = float(np.clip(bg['success'] + day_pts(d) + rng.normal(0, CFG['day_noise_sd']), .05, .95))
        nba = rng.multinomial(rng.poisson(bg['attempts_per_day'] * scale * q), ba)   # (96, 32)
        for j in range(ba.size):
            b, a = divmod(j, len(APPS))
            f = (1 - bg['success']) * SHARE.copy()
            f[BANK_COLS] *= BANK_MULT[b]
            f[APP_COLS] *= APP_MULT[a]
            f[0] = max((1 - p) - (f.sum() - f[0]), .05 * (1 - p))
            pr = np.tile(np.r_[p, f / f.sum() * (1 - p)], (96, 1))
            for bd, kind, who, lo, hi in CFG['blips']:
                if bd == d and who == (BANKS[b] if kind == 'bank' else APPS[a]):
                    hq = (qs + 900 > lo) & (qs < hi)
                    col = 1 + I['timeout_at_remitter_bank' if kind == 'bank' else 'customer_psp_timeout']
                    pr[hq, col] += pr[hq, 0] * CFG['blip_fail']
                    pr[hq, 0] *= 1 - CFG['blip_fail']
            cnt = rng.multinomial(nba[:, j], pr)                                # (96, 18)
            gen += cnt.sum(), cnt[:, 0].sum()
            qi, oi = np.nonzero(cnt)
            c = cnt[qi, oi]
            mer = (rng.multinomial(c, wm) > 0).sum(1)
            k = mer >= bg['min_merchants']
            res.append(pd.DataFrame(dict(sec=(d - 1) * DAY + qs[qi[k]], bank=BANKS[b], app=APPS[a],
                                         oi=oi[k], attempts=c[k], merchants=mer[k])))
    df = pd.concat(res, ignore_index=True)
    outcome = np.array(['success'] + [r[0] for r in REASONS], object)
    return pd.DataFrame(dict(bucket_start=to_ts(df.sec.values), bank=df.bank, app=df.app,
                             outcome=outcome[df.oi.values], attempts=df.attempts,
                             merchants=df.merchants)).sort_values(['bucket_start', 'bank', 'app', 'outcome']), \
        dict(attempts_per_day=round(gen[0] / len(days)), success_share=round(gen[1] / gen[0], 4))


def write_gz(path, n, make, chunk=400_000):
    """Gzip CSV in chunks: UTF-8, Unix line ends, no time stamp in the gzip header. Returns the CSV text's sha256."""
    h = hashlib.sha256()
    with open(path, 'wb') as raw, gzip.GzipFile(filename='', mode='wb', fileobj=raw, compresslevel=1, mtime=0) as gz:
        for lo in range(0, max(n, 1), chunk):
            b = make(lo, min(n, lo + chunk)).to_csv(index=False, header=lo == 0, lineterminator='\n').encode('utf-8')
            h.update(b)
            gz.write(b)
    return h.hexdigest()


def write_csv(path, df):
    b = df.to_csv(index=False, lineterminator='\n').encode('utf-8')
    with open(path, 'wb') as f:
        f.write(b)
    return hashlib.sha256(b).hexdigest()


def write_all(out, rng, T, O, R, P, E, BG, a):
    os.makedirs(out, exist_ok=True)
    nT, nO, nP = T['bank'].size, O['t1'].size, P['ord'].size
    tid, oid = ids(rng, 'token_', nT), ids(rng, 'order_', nO)
    mname, B, A = np.array(MERCH, object), np.array(BANKS, object), np.array(APPS, object)
    handle = np.array(CFG['app_handle'], object)

    def tokens(lo, hi):
        sl, n = slice(lo, hi), hi - lo
        app = T['app'][sl]
        hx = rng.integers(0, 16, (n, 32))
        hexs = np.where((app == APPS.index('Q'))[:, None], HEX_L[hx], HEX_U[hx]).astype(np.uint8)
        umn = np.char.add(np.char.add(hexs.view('S32').ravel().astype('U32'), '@'), handle[app].astype('U'))
        return pd.DataFrame(dict(
            token_id=tid[sl].astype('U'), customer_id=ids(rng, 'cust_', n).astype('U'),
            merchant=mname[T['merchant'][sl]], cohort=T['cohort'][sl], bank=B[T['bank'][sl]], app=A[app],
            umn=umn, notif_ref_format=T['notif_ref_format'][sl], registered_at=to_ts(T['reg'][sl]), reg_flow=T['flow'][sl],
            amount_type=T['amount_type'][sl], max_amount=T['max_amount'][sl].astype(int),
            frequency='monthly', rule='ON_OR_AFTER', rule_day=T['rule_day'][sl]))

    def orders(lo, hi):
        sl, n = slice(lo, hi), hi - lo
        par, cp = O['parent'][sl], O['coupled'][sl]
        return pd.DataFrame(dict(
            order_id=oid[sl].astype('U'), token_id=tid[O['tok'][sl]].astype('U'),
            merchant=mname[O['merchant'][sl]], kind=np.where(O['kind'][sl] == 0, 'first', 'represent'),
            rep_no=O['rep'][sl], parent_order_id=np.where(par >= 0, oid[np.maximum(par, 0)].astype('U'), ''),
            amount=O['amount'][sl].astype(int), due_date=dates(O['due'][sl]), cycle_start=dates(O['cyc'][sl]),
            cycle_end=dates(O['cyc'][sl] + 29), flow=np.where(cp, 'coupled', 'decoupled'),
            pdn_by=np.where(cp, 'razorpay', 'merchant'), created_at=to_ts(O['created'][sl]),
            pdn_sent_at=to_ts(O['sent'][sl]), pdn_status=np.where(O['pdn_ok'][sl], 'delivered', 'failed'),
            pdn_at=to_ts(O['pdn_at'][sl]), pdn_webhook_at=to_ts(O['pdn_at'][sl] + webhook_delay(rng, n)),
            status=np.array(['not_presented', 'paid', 'failed'], object)[R['status'][sl]],
            paid_at=to_ts(R['paid_at'][sl]), attempts=R['n_att'][sl]))

    def payments(lo, hi):
        sl, n = slice(lo, hi), hi - lo
        r, o = P['r'][sl], P['ord'][sl]
        f, rr = r >= 0, np.maximum(r, 0)
        raw = np.where(r == -1, 'SUCCESS', np.where(r == I['insufficient_funds'], IF_RAW[O['bank'][o]], RAW[rr]))
        blank = lambda arr: np.where(f, arr[rr], '')
        return pd.DataFrame(dict(
            payment_id=ids(rng, 'pay_', n).astype('U'), order_id=oid[o].astype('U'), attempt_no=P['k'][sl],
            attempted_at=to_ts(P['t'][sl]), status=np.where(f, 'failed', 'captured'),
            error_code=blank(CODE), error_source=blank(SOURCE), error_step=blank(STEP),
            error_reason=blank(RZ_REASON), raw_response=raw, responded_at=to_ts(P['resp'][sl]),
            webhook_event=np.where(f, 'payment.failed', 'payment.captured'),
            webhook_at=to_ts(P['resp'][sl] + webhook_delay(rng, n))))

    def latent(lo, hi):
        sl = slice(lo, hi)
        u = O['u'][sl]
        return pd.DataFrame(dict(order_id=oid[sl].astype('U'), s=O['s'][sl], cat=np.array(KEY, object)[O['cat'][sl]],
                                 u1=u[:, 0], u2=u[:, 1], u3=u[:, 2], u4=u[:, 3], ub=O['ub'][sl]))

    order = np.argsort(P['t'], kind='stable')                               # payments in time order
    P = {k: v[order] for k, v in P.items()}
    sha = dict(tokens=write_gz(f'{out}/tokens.csv.gz', nT, tokens), orders=write_gz(f'{out}/orders.csv.gz', nO, orders),
               payments=write_gz(f'{out}/payments.csv.gz', nP, payments), latent=write_gz(f'{out}/latent.csv.gz', nO, latent))
    ev = pd.DataFrame(dict(token_id=tid[E['tok']].astype('U'), merchant=mname[T['merchant'][E['tok']]], event=E['ev'],
                           at=to_ts(E['at']), webhook_at=to_ts(E['at'] + webhook_delay(rng, E['at'].size))))
    ev = ev.sort_values('at', kind='stable')
    sha['token_events'] = write_gz(f'{out}/token_events.csv.gz', len(ev), lambda lo, hi: ev.iloc[lo:hi])
    sha['network_agg'] = write_gz(f'{out}/network_agg.csv.gz', len(BG), lambda lo, hi: BG.iloc[lo:hi])
    dts = []
    for d, kind, who, lo, hi in CFG['blips']:
        b0, b1 = (d - 1) * DAY + lo, (d - 1) * DAY + hi
        dts.append(dict(id=ids(rng, 'down_', 1)[0].decode(), method='upi', instrument_type='bank' if kind == 'bank' else 'psp',
                        instrument=f'{kind.title()} {who}', severity='low', scheduled=False, status='resolved',
                        begin=to_ts([b0])[0], end=to_ts([b1])[0],
                        started_webhook_at=to_ts([b0 + rng.uniform(3, 8) * MIN])[0],
                        resolved_webhook_at=to_ts([b1 + rng.uniform(1, 5) * MIN])[0]))
    sha['downtimes'] = write_csv(f'{out}/downtimes.csv', pd.DataFrame(dts))
    sha['inbox'] = write_csv(f'{out}/inbox.csv', pd.DataFrame([
        dict(id=f'N{i + 1:02d}', at=to_ts([(d - 1) * DAY + int(hm[:2]) * H + int(hm[3:]) * MIN])[0],
             sender=snd, subject=sub, body=body, kind='noise') for i, (d, hm, snd, sub, body) in enumerate(INBOX)]))
    sha['errors'] = write_csv(f'{out}/errors.csv', pd.DataFrame(dict(
        key=KEY, razorpay_reason=RZ_REASON, code=CODE, source=SOURCE, step=STEP, description=[DESC[k] for k in KEY])))
    summary = dict(seed=a.seed, scale=a.scale, days=[CFG['first_day'], CFG['last_day']],
                   versions=dict(python=platform.python_version(), numpy=np.__version__, pandas=pd.__version__),
                   sha256_16=hashlib.sha256(''.join(f'{k} {v}\n' for k, v in sorted(sha.items())).encode()).hexdigest()[:16],
                   files={k: v[:16] for k, v in sha.items()},
                   rows=dict(tokens=nT, orders=nO, payments=nP, token_events=int(E['at'].size),
                             network_agg=len(BG), downtimes=len(dts), inbox=len(INBOX)),
                   background_before_suppression=a.bg_stats, config=CFG)
    with open(f'{out}/summary.json', 'w', encoding='utf-8', newline='\n') as f:
        json.dump(summary, f, indent=1, default=lambda x: x.item() if hasattr(x, 'item') else str(x))
    return summary


def main():
    ap = argparse.ArgumentParser(description='Normal-month generator for the Rail-Fault Agent eval (made-up data).')
    ap.add_argument('--scale', type=float, default=0.05, help='volume multiplier: 0.05 for daily work, 1 for the final numbers')
    ap.add_argument('--seed', type=int, default=7)
    ap.add_argument('--out', help='output folder (default data/normal_<scale>pct)')
    a = ap.parse_args()
    a.out = a.out or default_out(a.scale)
    t_start = time.time()
    rng = np.random.default_rng(a.seed)
    days = np.arange(CFG['first_day'], CFG['last_day'] + 1)
    noise = {m: rng.normal(0, CFG['day_noise_sd'], days.size) for m in MERCH}
    noise = {m: v - v.mean() for m, v in noise.items()}                       # month averages match the spec
    Ts, Os, off = [], [], 0
    for mi, (m, mc) in enumerate(CFG['merchants'].items()):
        T_m, O_m = first_presentments(mi, m, mc, days, noise[m], rng, a.scale)
        O_m['tok'] += off
        off += T_m['bank'].size
        Ts.append(T_m); Os.append(O_m)
    T, rounds, Rs, Ps, base = stack(Ts), [stack(Os)], [], [], 0
    while True:
        P_r, R_r = resolve(rounds[-1], rng)
        Ps.append(P_r); Rs.append(R_r)
        if len(rounds) > CFG['merchants']['M1']['represent']:
            break
        nxt = represent(rounds[-1], R_r, rng, noise['M1'], len(rounds), base)
        base += rounds[-1]['t1'].size
        if not nxt['t1'].size:
            break
        rounds.append(nxt)
    offs = np.cumsum([0] + [r['t1'].size for r in rounds[:-1]])
    O, R = stack(rounds), stack(Rs)
    P = stack([{**p, 'ord': p['ord'] + o} for p, o in zip(Ps, offs)])
    E = token_events(rng, T, O, R, P)
    BG, a.bg_stats = background(rng, days, a.scale)
    s = write_all(a.out, rng, T, O, R, P, E, BG, a)
    print(f"wrote {a.out}: " + ', '.join(f'{k} {v:,}' for k, v in s['rows'].items())
          + f" in {time.time() - t_start:.0f}s; content sha256 {s['sha256_16']}")


if __name__ == '__main__':
    main()

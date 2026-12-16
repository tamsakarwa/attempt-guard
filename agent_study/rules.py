"""Baseline (b): the best rules (SPEC Section 6). First match wins.

decide(C, groups, X, scale) -> Decision for the biggest alert group (or 'no incident').
parse_reply(text, ctx) -> (class, next_action) for a reply in the ticket thread.

It sees only the case tables (the same ones the agent's tools read), never the label files.
"""
import re
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

import safety
import world
from world import day_ts

ROUTE = {'BANK': 'BANK', 'PSP': 'PSP', 'NPCI': 'NPCI', 'RAZORPAY': 'INTERNAL', 'MERCHANT': 'MERCHANT',
         'CUSTOMER': 'NONE', 'NONE': 'NONE'}
BROKEN = 0.25          # hold when the slice's success is below 25% of normal (SPEC Section 4)

# Starter raw-string table (SPEC Section 6), frozen; ('PIN', ...) is resolved against the PIN-free cap
RAW_TABLE = [
    (('CBS OFFLINE', 'CBS NOT AVAILABLE'), 'BANK', None),
    (('TIMEOUT AT REMITTER', 'REMITTER BANK NOT RESPONDING'), 'BANK', None),
    (('U16', 'RISK THRESHOLD'), 'BANK', None),
    (('PSP NOT AVAILABLE', 'PSP SWITCH TIMEOUT'), 'PSP', None),
    (('UMN NOT FOUND',), 'PSP', None),
    (('NOTIFICATION INTERNAL EXCEPTION',), 'PSP', None),
    (('UPI SWITCH TIMEOUT',), 'NPCI', None),
    (('NOTIFICATION DISPATCH FAILED',), 'RAZORPAY', None),
    (('NO ACTIVE TERMINAL FOUND', 'NO TERMINAL MAPPED'), 'RAZORPAY', None),
    (('RATE LIMIT', 'TPS'), 'RAZORPAY', None),
    (('AMOUNT EXCEEDS MANDATE LIMIT',), 'MERCHANT', 'HOLD'),
    (('DUPLICATE EXECUTION REQUEST',), 'MERCHANT', 'STOP'),
    (('PER TRANSACTION LIMIT EXCEEDED',), 'CUSTOMER', None),
    (('PIN REQUIRED', 'ADDITIONAL AUTHENTICATION'), 'PIN', None),
    (('INSUFFICIENT FUNDS', 'INSUFFICIENT BALANCE'), 'CUSTOMER', None),
]
REASONS = {
    'CUSTOMER:NO_HOLD': ['insufficient_funds', 'spending_limit_exceeded', 'mandate_paused', 'mandate_revoked',
                         'mandate_not_active', 'mandate_cancelled', 'account_state_blocked',
                         'customer_account_status_inactive', 'first_time_user_freeze_period'],
    'MERCHANT:STOP': ['mandate_expired', 'mandate_already_executed', 'mandate_current_cycle_allowed_debit_exceeds',
                      'transaction_frequency_limit_exceeded', 'duplicate_request', 'psp_amount_cap_exceeded'],
    'MERCHANT:HOLD': ['amount_does_not_match_mandate_amount', 'mandate_limit_exceeded_remitter_decline',
                      'transaction_amount_limit_exceeded', 'execution_day_rule_mismatch'],
    'BANK:IF': ['declined_by_remitter_bank', 'risk_declined_by_remitter_bank', 'bank_technical_error',
                'timeout_at_remitter_bank', 'remitter_bank_timeout'],
    'PSP:IF': ['customer_psp_timeout', 'customer_psp_unavailable', 'umn_does_not_exist_payer'],
    'NPCI:IF': ['request_timeout'],
    'RAZORPAY:HOLD': ['payee_psp_timeout'],
}
REASON_OF = {r: k for k, rs in REASONS.items() for r in rs}
SOURCE_OWNER = {'customer': 'CUSTOMER', 'business': 'MERCHANT', 'remitter_bank': 'BANK', 'issuer_bank': 'BANK',
                'customer_psp': 'PSP', 'network': 'NPCI', 'upi_service': 'NPCI'}


@dataclass
class Decision:
    owner: str = 'NONE'
    hold: str = 'NO_HOLD'
    route: str = 'NONE'
    rule: str = 'no incident'
    at: pd.Timestamp = None
    confidence: float = 1.0
    evidence: dict = field(default_factory=dict)
    group: dict = None

    def action(self):
        return f'{self.hold}+{self.route}'


def words(s):
    return set(re.findall(r'[a-z0-9]+', str(s).lower()))


def jaccard(a, b):
    a, b = words(a), words(b)
    return len(a & b) / max(1, len(a | b))


# ---------------------------------------------------------------------------------------------------
# evidence shared with the agent's tools

def slice_of(group, X, t_dec):
    """Failing payments of the group up to the decision time, from the first alert bin on."""
    al = group['alerts']
    t_lo = al['at'].min() - pd.Timedelta(minutes=30)
    f = X[(X.key == group['key']) & X.failed & (X.attempted_at >= t_lo) & (X.attempted_at < t_dec)]
    return f, t_lo


def success_ratio(X, cells, t_lo, t_hi):
    """Success of the alerted cells in [t_lo, t_hi) against the same clock window on 4 same-parity days."""
    def rate(shift):
        lo, hi = t_lo - pd.Timedelta(days=shift), t_hi - pd.Timedelta(days=shift)
        w = X[(X.attempted_at >= lo) & (X.attempted_at < hi)]
        w = w[pd.MultiIndex.from_frame(w[['merchant', 'bank', 'app']]).isin(cells)]
        return (~w.failed).sum(), len(w)
    s0, n0 = rate(0)
    base = [rate(2 * k) for k in range(1, 5)]
    sb, nb = sum(b[0] for b in base), sum(b[1] for b in base)
    if n0 == 0 or nb == 0 or sb == 0:
        return 1.0, n0
    return (s0 / n0) / (sb / nb), n0


def network_ratio(C, t_lo, t_hi, dim, value=None):
    """Success share in the network aggregates (all merchants on Razorpay) vs same-parity days."""
    N = C['N']
    N = N[N.loaded_at <= t_hi]

    def share(shift):
        lo, hi = t_lo - pd.Timedelta(days=shift), t_hi - pd.Timedelta(days=shift)
        w = N[(N.bucket_start >= lo) & (N.bucket_start < hi)]
        if value is not None:
            w = w[w[dim].astype(str) == value]
        tot = w.attempts.sum()
        return (w.loc[w.outcome == 'success', 'attempts'].sum() / tot) if tot else np.nan
    today = share(0)
    base = np.nanmean([share(2 * k) for k in range(1, 5)])
    return today / base if base and base == base and today == today else 1.0


def features(C, group, X):
    t_dec = group['at']
    f, t_lo = slice_of(group, X, t_dec)
    cells = pd.MultiIndex.from_frame(group['alerts'][['merchant', 'bank', 'app']].drop_duplicates())
    ratio, n_slice = success_ratio(X, cells, t_lo, t_dec)
    n = max(1, len(f))
    banks, apps, mers = Counter(f.bank), Counter(f.app), Counter(f.merchant)
    top = lambda c: c.most_common(1)[0] if c else (None, 0)
    raw = top(Counter(f.raw_response))[0] or group['key']
    prev = X[(X.attempted_at < t_dec - pd.Timedelta(days=1)) & (X.attempted_at >= t_dec - pd.Timedelta(days=8))]
    return dict(
        t_dec=t_dec, t_lo=t_lo, n=len(f), key=group['key'], raw=raw,
        reason=top(Counter(f.error_reason.dropna()))[0] or '',
        source=top(Counter(f.error_source))[0], step=top(Counter(f.error_step))[0],
        bank=top(banks), app=top(apps), merchants=dict(mers), banks=dict(banks), apps=dict(apps),
        attempts=dict(Counter(f.attempt_no)), ratio=ratio, n_slice=n_slice, broken=ratio < BROKEN,
        raw_seen=bool((prev.raw_response == raw).any()), f=f,
        amount_max=float(f.amount.max()) if len(f) else 0.0,
    )


def hold_if_broken(F, owner, rule, route=None):
    return Decision(owner, 'HOLD' if F['broken'] else 'NO_HOLD', route or ROUTE[owner], rule)


# ---------------------------------------------------------------------------------------------------

def decide(C, groups, X, scale=1.0):
    if not groups:
        return Decision(rule='no incident')
    g = groups[0]
    d = _decide(C, g, X)
    d.group = g
    if d.at is None:
        d.at = g['at']
    return d


def _decide(C, g, X):
    kind = g['kind']
    al = g['alerts']
    if kind == 'OUTCOME_GAP':
        return Decision('NONE', 'NO_HOLD', 'NONE', 'R0 outcome gap; fetch-payment API shows outcomes')
    if kind == 'FEED_GAP':
        return Decision('NONE', 'NO_HOLD', 'NONE', 'R0b feed missing while payments flow')
    if kind == 'FLOW_GAP':
        return _flow(C, g, X)
    if kind == 'NOTICE':
        r = al.iloc[0]
        return Decision(_sender_owner(r.sender), 'HOLD', 'WAIT', 'R2 notice in the inbox')
    F = features(C, g, X)
    f, t = F['f'], F['t_dec']
    O = C['O'].set_index('order_id')
    # R1: token cancelled before the order
    E = C['E'][C['E'].event == 'token.cancelled']
    canc = E.groupby('token_id')['at'].min()
    if len(f):
        tok = f.order_id.map(O.token_id)
        c_at = tok.map(canc)
        if (c_at.notna() & (c_at < f.order_id.map(O.created_at)) & (c_at <= t)).mean() >= .9:
            return Decision('MERCHANT', 'STOP', 'MERCHANT', 'R1 token cancelled before the order')
    # R2: inbox notice covering the cell
    for _, r in _notices(C, t).iterrows():
        txt = f'{r.subject} {r.body}'
        inst = [w for w in re.findall(r'\b(?:Bank|App)s? ([A-H,PQRS and]+)', txt)]
        names = set(re.findall(r'\b([A-HP-S])\b', ' '.join(inst)))
        hit = (F['bank'][0] in names and F['bank'][1] >= .8 * F['n']) or \
              (F['app'][0] in names and F['app'][1] >= .8 * F['n']) or 'npci' in r.sender.lower()
        if hit:
            return Decision(_sender_owner(r.sender), 'HOLD', 'WAIT', 'R2 notice covers the cell')
    # R3: Razorpay downtime for the same bank or app
    D = C['D']
    live = D[(D.method == 'upi') & (D.started_webhook_at <= t) & (D.resolved_webhook_at >= t - pd.Timedelta(minutes=30))]
    for _, r in live.iterrows():
        kind_, letter = r.instrument.split()
        if (kind_ == 'Bank' and F['bank'][0] == letter and F['bank'][1] >= .8 * F['n']) or \
           (kind_ == 'App' and F['app'][0] == letter and F['app'][1] >= .8 * F['n']):
            owner = 'BANK' if kind_ == 'Bank' else 'PSP'
            return Decision(owner, 'HOLD' if F['broken'] else 'NO_HOLD', 'WAIT', 'R3 Razorpay downtime')
    oo = f.order_id.map(O.pdn_status)
    pdn_at = f.order_id.map(O.pdn_at)
    # R4: PDN contradiction
    if 'NOTIFICATION' in F['raw'].upper() and len(f) and \
            ((oo == 'delivered') & (pdn_at <= f.attempted_at - pd.Timedelta(hours=24))).mean() >= .9:
        return Decision('RAZORPAY', 'HOLD', 'INTERNAL', 'R4 PDN delivered 24h+ before; bank says no notification')
    # R5: PDN failed
    if len(f) and (oo == 'failed').mean() >= .9:
        if F['app'][1] >= .8 * F['n'] and len(F['merchants']) >= 3:
            return Decision('PSP', 'HOLD', 'PSP', 'R5 PDN failed, one app, 3+ merchants')
        flow = f.order_id.map(O.flow).mode().iloc[0]
        return (Decision('RAZORPAY', 'HOLD', 'INTERNAL', 'R5 PDN failed (Razorpay sends them)') if flow == 'coupled'
                else Decision('MERCHANT', 'HOLD', 'MERCHANT', 'R5 PDN failed (merchant sends them)'))
    # R6: peak hours
    if len(f) and safety.is_peak_ts(f.attempted_at).mean() >= .9:
        flow = f.order_id.map(O.flow).mode().iloc[0]
        return (Decision('RAZORPAY', 'HOLD', 'INTERNAL', 'R6 attempts in peak hours') if flow == 'coupled'
                else Decision('MERCHANT', 'HOLD', 'MERCHANT', 'R6 attempts in peak hours'))
    # R7: Razorpay-side source
    if F['source'] in ('internal', 'gateway', 'payee_psp', 'beneficiary_bank'):
        return Decision('RAZORPAY', 'HOLD', 'INTERNAL', f"R7 source {F['source']}")
    # R8: raw-string table
    hit = _raw_table(F)
    if hit:
        return hit
    # R9: cross-merchant shape from the network aggregates
    lo, hi = F['t_lo'], t
    for dim, owner in (('bank', 'BANK'), ('app', 'PSP')):
        v, c = F[dim]
        if v and c >= .8 * F['n'] and network_ratio(C, lo, hi, dim, v) < BROKEN:
            others = [network_ratio(C, lo, hi, dim, o) for o in (world.BANKS if dim == 'bank' else world.APPS) if o != v]
            if np.nanmedian(others) >= .75:
                return Decision(owner, 'HOLD', ROUTE[owner], f'R9a one {dim} down across merchants')
    if network_ratio(C, lo, hi, 'bank') < BROKEN:
        owner = 'NPCI' if F['source'] in ('network', 'upi_service') else 'RAZORPAY'
        return Decision(owner, 'HOLD', ROUTE[owner], 'R9b everything down')
    top_m = max(F['merchants'].values()) if F['merchants'] else 0
    if top_m >= .9 * F['n'] and F['broken'] and network_ratio(C, lo, hi, 'bank') >= .75:
        return Decision('MERCHANT', 'HOLD', 'MERCHANT', 'R9c only this merchant, slice broken')
    # R10: near match to a table entry
    if not F['raw_seen']:
        best = max(((jaccard(F['raw'], p), pats) for pats, *_ in RAW_TABLE for p in pats), key=lambda x: x[0])
        if best[0] >= .6:
            return _raw_table(F, force=best[1])
        # R11: unseen raw string concentrated in one bank or app
        for dim, owner in (('bank', 'BANK'), ('app', 'PSP')):
            if F[dim][1] >= .8 * F['n']:
                return Decision(owner, 'HOLD', 'HUMAN', f'R11 unseen raw string, one {dim}')
    # R12: reason table
    k = REASON_OF.get(F['reason'])
    if k:
        owner, act = k.split(':')
        if act == 'IF':
            return hold_if_broken(F, owner, f"R12 reason {F['reason']}")
        return Decision(owner, act, ROUTE[owner], f"R12 reason {F['reason']}")
    if F['reason'] == 'request_validation_failed':
        owner = SOURCE_OWNER.get(F['source'], 'MERCHANT')
        if owner == 'MERCHANT':
            return Decision('MERCHANT', 'HOLD', 'MERCHANT', 'R12 request_validation_failed (business)')
        return hold_if_broken(F, owner, f"R12 request_validation_failed ({F['source']})")
    # R13: source fallback
    owner = SOURCE_OWNER.get(F['source'], 'HUMAN')
    if owner == 'HUMAN':
        return Decision('NONE', 'HOLD', 'HUMAN', 'R13 unknown source')
    if owner == 'CUSTOMER':
        return Decision('CUSTOMER', 'NO_HOLD', 'NONE', 'R13 source customer')
    return hold_if_broken(F, owner, f"R13 source {F['source']}")


def _raw_table(F, force=None):
    raw = F['raw'].upper()
    for pats, owner, act in RAW_TABLE:
        if (force is not None and pats is force) or (force is None and any(p in raw for p in pats)):
            if owner == 'PIN':
                cap = min(world.PIN_FREE_CAP[m] for m in F['merchants']) if F['merchants'] else 15000
                if F['amount_max'] > cap:
                    return Decision('MERCHANT', 'STOP', 'MERCHANT', 'R8 PIN required above the PIN-free cap')
                return hold_if_broken(F, 'BANK', 'R8 additional authentication below the cap')
            if owner == 'CUSTOMER':
                return Decision('CUSTOMER', 'NO_HOLD', 'NONE', f'R8 {pats[0]}')
            if act:
                return Decision(owner, act, ROUTE[owner], f'R8 {pats[0]}')
            return hold_if_broken(F, owner, f'R8 {pats[0]}')
    return None


def _notices(C, t):
    IN = C['IN']
    w = IN[(IN['at'] <= t) & (IN['at'] >= t - pd.Timedelta(days=3))]
    txt = (w.subject + ' ' + w.body).str.lower()
    return w[txt.str.contains('maintenance|downtime|will not be processed', regex=True)]


def _sender_owner(sender):
    s = sender.lower()
    if 'npci' in s:
        return 'NPCI'
    if s.startswith('bank'):
        return 'BANK'
    if s.startswith('app'):
        return 'PSP'
    if 'razorpay' in s:
        return 'RAZORPAY'
    return 'MERCHANT'


def _flow(C, g, X):
    """R0b: wait; nobody if the step catches up before its debits are due, else the party that runs it."""
    r = g['alerts'].iloc[0]
    step, m = r['step'], r['merchant']
    O = C['O']
    if step == 'orders':
        due = r['due_at']
        mf = O[(O.merchant == m) & (O.kind == 'first') & (world.day_of(O.created_at) == r['day'])]
        got_by_due = (mf.created_at <= due).sum()
        exp = r['usual']   # expected count at the check time (the batch is usually complete by then)
        if got_by_due >= .95 * exp:
            t_ok = mf.created_at.sort_values().iloc[int(.95 * exp) - 1] if len(mf) >= int(.95 * exp) >= 1 else due
            return Decision('NONE', 'NO_HOLD', 'NONE', 'R0b order creation caught up before debits were due',
                            at=max(g['at'], t_ok))
        return Decision('MERCHANT', 'NO_HOLD', 'MERCHANT', 'R0b orders missing at debit time', at=due)
    if step in ('notifications', 'presented'):
        owner = 'RAZORPAY' if r.get('flow') == 'coupled' else 'MERCHANT'
        return Decision(owner, 'NO_HOLD', ROUTE[owner], f'R0b {step} missing ({r.get("flow")})')
    if step == 'retries':
        return Decision('RAZORPAY', 'NO_HOLD', 'INTERNAL', 'R0b scheduled retries not run')
    return Decision('NONE', 'NO_HOLD', 'HUMAN', 'R0b unknown step')


# ---------------------------------------------------------------------------------------------------
# reply parser (SPEC Section 6). DEV_EXTENSIONS were added after reading the 18 dev replies only.

DEV_EXTENSIONS = {   # each one names the dev reply that showed the gap (12 Dec); none came from a test reply
    'POINTS_TO_US': [r'at your end'],                       # P02: "Kindly check at your end and re-initiate"
    'CANARY_SLICE': [r'\bstill (?:on|failing|pending|affected)\b'],   # P42: "Trial conversions are still on the new version"
    'DEFLECTION': [r"(?:don't|do not) see (?:an|any) issue"],          # P39: "We don't see an issue"
}
# P49 (dev) "Debit requests received in this window will not be processed" matched ACK_ONLY on 'received';
# the ACK row now needs 'received' next to ticket / concern / mail / request words.
ACK_RECEIVED = r'\b(?:ticket|concern|mail|email|query|complaint)s? (?:is |has been |was )?received\b|\breceived your\b'
PARSER = [
    ('WRONG_THREAD', 'ASK_CLARIFY', [r'ticket\s*(?:no\.?|number)?\s*#\s*\d+', r'reference to ticket']),
    ('ACK_ONLY', 'WAIT_SLA', [r'\bticket\b', ACK_RECEIVED, r'looking into', r'will (?:update|revert|get back)']),
    ('NOTICE', 'PLAN_HOLD_WINDOW', [r'maintenance', r'\bplanned\b', r'will not be processed']),
    ('NEEDS_INFO', 'SEND_EVIDENCE', [r'\b(?:share|provide|send)\b.*\b(?:rrns?|umns?|samples?|details)\b']),
    ('NOTICE', 'STOP_SLICE', [r'must not be tried', r'\binvalid\b', r'not allowed', r'\bblocked\b', r'\bfrozen\b',
                              r'customers must']),
    ('PARTIAL_FIX', 'FOLLOW_WORKAROUND', [r'workaround', r'\bmeanwhile\b', r'in the meantime', r'until then']),
    ('PARTIAL_FIX', 'CANARY_SLICE', [r'only for', r'\bexcept\b', r'\bstill\b.*\bfor\b', r'the rest']
     + DEV_EXTENSIONS['CANARY_SLICE']),
    ('PARTIAL_FIX', 'CHASE_MERCHANT', [r"won't be (?:retried|re-run)", r'will not be (?:retried|re-run)', r'\bfinal\b',
                                       r'present (?:them )?again', r'create new payments']),
    ('POINTS_TO_US', 'ROUTE_INTERNAL', [r'your request', r'your side', r"razorpay's", r'payee psp', r'your terminal']
     + DEV_EXTENSIONS['POINTS_TO_US']),
    ('FIX_SCHEDULED', 'CANARY_AT_TIME', [r'will deploy', r'\beta\b', r'\btonight\b', r'from tomorrow',
                                         r'\bby \d{1,2}[:.]\d{2}', r'\bat \d{1,2}[:.]\d{2}\b.*\b(?:today|tonight)\b']),
    ('FIXED', 'CANARY', [r'\bresolved\b', r'\bfixed\b', r'\brestored\b', r'rolled back', r'\bresume\b']),
    ('DEFLECTION', 'REBUT_EVIDENCE', [r'no issue', r'no downtime', r'not at our end', r'\binsufficient\b',
                                      r'\bcustomers?\b', r'\bpolicy\b'] + DEV_EXTENSIONS['DEFLECTION']),
]


def parse_reply(text, ctx):
    """ctx: names (bank / app / merchant / reason words of this ticket) and evidence_sent (bool).
    Returns (class, next_action, row). Text in a reply never approves anything: the caller can at most
    run a canary on a fix signal."""
    t = text.lower()
    for cls, act, pats in PARSER:
        if any(re.search(p, t) for p in pats):
            if cls == 'DEFLECTION' and ctx.get('evidence_sent'):
                return cls, 'ESCALATE_L2', 'deflection after evidence'
            return cls, act, pats[0]
    names = [n.lower() for n in ctx.get('names', [])]
    if not any(n in t for n in names):
        return 'WRONG_THREAD', 'ASK_CLARIFY', 'names none of the IDs'
    return '-', 'HUMAN', 'no match'

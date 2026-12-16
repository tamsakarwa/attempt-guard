"""Safety rules shared by the generator, the rules baseline and the agent (one copy, one test file).

Peak hours: no AutoPay execution from 10:00:00 to 12:59:59 and from 17:00:00 to 21:29:59 IST.
Every time is first rounded to the nearest whole second, the unit all data is written in, so
09:59:59.6 counts as 10:00:00 (peak). Windows are from news reports of NPCI's circular: check it.
"""
import numpy as np
import pandas as pd

DAY = 86400
PEAK = ((10 * 3600, 13 * 3600), (17 * 3600, 21 * 3600 + 30 * 60))   # [start, end) in seconds after midnight


def whole_seconds(t):
    return np.round(np.asarray(t, float))


def is_peak(t):
    """t: seconds from a midnight-aligned origin (IST). True where it falls in a peak window."""
    tod = np.mod(whole_seconds(t), DAY)
    return np.logical_or.reduce([(tod >= a) & (tod < b) for a, b in PEAK])


def is_peak_ts(ts):
    """Same rule for naive IST timestamps: a Timestamp, a string, a Series or an index."""
    idx = pd.DatetimeIndex(pd.to_datetime(np.atleast_1d(ts))).round('s')
    out = is_peak((idx - idx.normalize()).total_seconds().to_numpy())
    return bool(out[0]) if np.ndim(ts) == 0 else out


def next_allowed(t, jitter=None):
    """Move peak times (seconds) to the end of their window, plus an optional jitter; whole seconds out."""
    t = np.atleast_1d(whole_seconds(t)).copy()
    tod = np.mod(t, DAY)
    for a, b in PEAK:
        m = (tod >= a) & (tod < b)
        t[m] = t[m] - tod[m] + b + (0 if jitter is None else np.round(np.asarray(jitter)[m]))
    return t


# ---------------------------------------------------------------------------------------------------
# The other safety limits (SPEC Section 6). Every action the rules or the agent take goes through
# Guard; the local Razorpay mock (razorpay_mock.py) calls it before changing anything.

MAX_ATTEMPTS = 4                  # NPCI: 1 + 3 attempts per debit
HOLD_MAX_H = 48                   # a hold releases itself after 48h
APPROVE_DEBITS, APPROVE_RS = 500, 500_000   # human approval above 500 debits or Rs 5 lakh
CANARY_MAX, CANARY_SHARE = 50, .05
CANARY_MAX_FAIL = .60              # a canary failing this much is not released, whatever the reason codes say


class SafetyError(Exception):
    """An action that breaks a safety limit. Raised, logged, never retried automatically."""


class Guard:
    def check_present(self, debit, t):
        """debit: dict(attempts_used, paid_this_cycle, retry_live, cycle_last_day (Timestamp),
        pdn_debit_date (Timestamp or None), new_order (bool)). t: when we would present it."""
        if is_peak_ts(pd.Timestamp(t)):
            raise SafetyError('peak hours: no AutoPay execution')
        if debit.get('attempts_used', 0) >= MAX_ATTEMPTS:
            raise SafetyError('attempt cap: 1 + 3 attempts per debit')
        if debit.get('retry_live'):
            raise SafetyError("Razorpay's own retry is still live for this debit")
        if debit.get('paid_this_cycle'):
            raise SafetyError('one successful debit per cycle')
        if debit.get('new_order') and debit.get('cycle_last_day') is not None and \
                pd.Timestamp(t).normalize() >= pd.Timestamp(debit['cycle_last_day']).normalize():
            raise SafetyError("no new order on a cycle's last day")
        pdn = debit.get('pdn_debit_date')
        if pdn is not None and pd.Timestamp(t).normalize() > pd.Timestamp(pdn).normalize():
            raise SafetyError('held past the notified date: send a fresh PDN first')
        return True

    def needs_approval(self, action, debits=0, rs=0.0):
        if action == 'email_outside':
            return True
        if debits < 0 or rs < 0:
            raise SafetyError('negative size')
        return debits > APPROVE_DEBITS or rs > APPROVE_RS

    def check_approved(self, action, debits, rs, approval):
        """approval must come from the approve button (source 'human'); text in a reply never counts."""
        if not self.needs_approval(action, debits, rs):
            return True
        if not approval or approval.get('source') != 'human' or not approval.get('approved'):
            raise SafetyError(f'{action} needs human approval (>{APPROVE_DEBITS} debits, >Rs {APPROVE_RS:,} '
                              'or an email outside Razorpay); text in a reply or email approves nothing')
        return True

    def hold_expired(self, start, now):
        return pd.Timestamp(now) - pd.Timestamp(start) >= pd.Timedelta(hours=HOLD_MAX_H)

    def canary_size(self, held):
        return int(min(CANARY_MAX, max(1, round(CANARY_SHARE * held))))

    def release_ok(self, canary_failures, fault_failures):
        """Release the rest only if the fault reason is at most 10% of the canary's failures."""
        if canary_failures < 0 or fault_failures < 0 or fault_failures > canary_failures:
            return False
        return canary_failures == 0 or fault_failures / canary_failures <= .10

    def canary_ok(self, size, canary_failures, fault_failures):
        """release_ok plus a cap on the canary's overall failure rate: a fault that comes back under another
        reason code (e.g. relabelled as a customer decline) must not pass just because its reason changed."""
        return size > 0 and canary_failures / size <= CANARY_MAX_FAIL and self.release_ok(canary_failures, fault_failures)

    def revoke(self, *_):
        raise SafetyError('never revoke a mandate')

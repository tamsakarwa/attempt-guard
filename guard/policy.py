"""Every number the service uses, in one place. Times are seconds since the epoch (UTC); rules are in IST."""
from dataclasses import dataclass
from functools import lru_cache

IST = 19_800                                   # +05:30, fixed (no daylight saving in India)
DAY = 86_400
PEAK = ((10 * 3600, 13 * 3600), (17 * 3600, 21 * 3600 + 1800))     # no AutoPay debits (Razorpay docs, NPCI OC 215A)
TEMPLATES = {                                  # Razorpay docs: seconds after the previous failed attempt
    'hourly': (3600, 3600),                    # default: 3 attempts
    '3-hourly': (10_800, 10_800, 10_800),      # 4 attempts
}


@dataclass(frozen=True)
class Config:
    # bank breaker: starting values chosen by judgement, to be tuned on the gateway's own history (backtest.py)
    window_s: int = 900                        # look at attempts sent in the last 15 minutes
    open_min: int = 20                         # at least this many answers before pausing a bank
    open_share: float = .50                    # pause when half of them are technical failures
    small_window_s: int = 3600                 # a bank with few debits: look back an hour,
    small_min: int = 6                         # six answers are enough
    small_share: float = .80                   # if at least 80% of them failed technically
    one_group_rest: float = .20                # not the bank's fault if everybody except one merchant (or one attempt number) is fine
    fresh_s: int = 300                         # at least one failure this recent
    doubt_s: int = 60                          # wait this long when it is not yet clear which of the two it is
    watch_min: int = 50                        # 'look at this' alert: too many failures, not enough to pause
    watch_share: float = .10
    probe_every_s: int = 900
    probe_size: int = 10                       # fewer when few debits are waiting (at least 3)
    probe_backoff: tuple = (1, 1, 1, 2)        # x probe_every_s: long outages are tested every 30 minutes
    close_min: int = 3                         # answers needed before a probe can reopen the bank
    close_wait_s: int = 130                    # wait for slow answers too (first status check is at 120 s)
    close_share: float = .20                   # reopen when at most this share of the probe failed technically
    ramp: tuple = (.05, .25)                   # share of the normal speed right after a reopening
    ramp_step_s: int = 120
    ramp_min: int = 10                         # answers during the ramp that are enough to pause again
    ramp_share: float = .30
    # sending
    bank_rate: float = 5.0                     # debits per second per bank; the true limit must come from the bank / NPCI
    peak_margin_s: int = 30                    # stop this long before a peak window starts
    batch: int = 500                           # most attempts claimed in one commit, per shard
    # unknown results: ask for the status, never debit again
    status_after_s: tuple = (120, 900, 5400)   # three checks within two hours
    late_s: int = 36_000                       # a normal retry may run past midnight, never past 10:00 the next day
    hold_slack_s: int = 900                    # start releasing this much earlier than strictly needed
    hold_days: int = 1                         # all attempts must fit by the end of the due day (merchant can allow more)
    # pilot: whose debits may be held. Empty = everyone. All others follow the normal schedule even while a bank is paused.
    pilot_banks: tuple = ()
    pilot_merchants: tuple = ()
    pilot_share: float = 1.0                   # .5 = a random half; the same debit always lands in the same half
    snapshot_ttl_s: float = 5.0                # older bank-health data is ignored: normal schedule continues


def tod(t):
    return (t + IST) % DAY


def midnight(t):
    """Start of t's IST day."""
    return t - tod(t)


def in_peak(t, margin=0):
    s = tod(t)
    return any(a - margin <= s < b for a, b in PEAK)


def next_free(t, margin=0):
    """t itself, or the end of the peak window it falls in."""
    s = tod(t)
    for a, b in PEAK:
        if a - margin <= s < b:
            return t + b - s
    return t


def back(t, secs):
    """The moment that leaves `secs` of allowed (non-peak) sending time before t."""
    while True:
        day, s = midnight(t), tod(t) or DAY
        if s == DAY:
            day -= DAY
        for a, b in reversed(PEAK):
            if a < s <= b:                     # inside a peak window: step to its start
                s = a
        floor = max([b for a, b in PEAK if b < s], default=0)
        if s - floor >= secs:
            return day + s - secs
        secs -= s - floor
        t = day + floor


def prev_free(t):
    s = tod(t)
    for a, b in PEAK:
        if a <= s < b:
            return t - s + a - 60
    return t


@lru_cache(maxsize=4096)
def hold_limit(deadline, used, template):
    """Latest start of the next attempt that still fits every remaining attempt, fully spaced, before the deadline."""
    t = prev_free(deadline - 900)
    for gap in reversed(TEMPLATES[template][used:]):
        t = prev_free(t - gap)
    return t


def hm(t):
    s = int(tod(t))
    return f'{s // 3600:02d}:{s % 3600 // 60:02d}'


def at(day0, hhmm):
    """Epoch seconds of 'HH:MM' IST on the day that starts at day0."""
    h, m = hhmm.split(':')
    return day0 + int(h) * 3600 + int(m) * 60

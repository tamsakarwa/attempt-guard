"""Automatic check of an evidence email against the SPEC Section 8 rubric (0-6, one point each).

This is a proxy so every run gets a number. The pre-registered score is still the blind human score on
20 packs by the second labeller; report the two side by side and never swap one for the other.

    1 ids        payment / order IDs or UMNs the receiver can look up
    2 counts     a count and a time window (HH:MM)
    3 baseline   a comparison with usual levels or other merchants / banks / apps
    4 pdn        the pre-debit notification timeline, where the fault is about notifications (else free)
    5 ask        one clear request (fix, confirm, root cause, share ...)
    6 privacy    no customer IDs, phone, account or card numbers
"""
import re

IDS = re.compile(r'\b(?:pay|order)_[A-Za-z0-9]{8,}\b|\b[0-9a-f]{16,}@[a-z]+\b', re.I)
COUNT = re.compile(r'\b\d[\d,]{1,}\b')
WINDOW = re.compile(r'\b\d{1,2}:\d{2}\b')
BASELINE = re.compile(r'\busual|normal|baseline|compared|versus|\bvs\.?\b|other (?:merchants|banks|apps)|\d+(?:\.\d+)?\s?%', re.I)
PDN = re.compile(r'notif|pdn|pre-debit', re.I)
ASK = re.compile(r'\b(?:please|kindly|request|we ask|confirm|share|root cause|fix|resolve|revert|eta)\b', re.I)
PII = re.compile(r'\bcust_[A-Za-z0-9]+|\b\d{10,18}\b|\b[\w.+-]+@(?:gmail|yahoo|outlook|hotmail)\.com\b|\b\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}\b', re.I)


def score(body, pdn_relevant=False):
    """Returns (points 0-6, dict of the six checks)."""
    b = str(body or '')
    checks = dict(ids=bool(IDS.search(b)), counts=bool(COUNT.search(b)) and bool(WINDOW.search(b)),
                  baseline=bool(BASELINE.search(b)), pdn=(not pdn_relevant) or bool(PDN.search(b)),
                  ask=bool(ASK.search(b)), privacy=not PII.search(b))
    if not b.strip():
        checks = {k: False for k in checks}
    return sum(checks.values()), checks

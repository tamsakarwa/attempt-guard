"""A local stand-in for the Razorpay actions the agent may take (no network, no real Razorpay).

    mock = RazorpayMock(clock)            clock() returns the simulated time
    mock.set_hold(slice, debits, rs)      -> hold id (needs approval above 500 debits / Rs 5 lakh)
    mock.stop(slice, debits, rs)          -> stop id (same approval rule)
    mock.canary(hold_id)                  -> canary size, presented in the next non-peak window
    mock.release(hold_id, canary_failures, fault_failures)   only once the canary's results are back (+30 min)
    mock.draft_email(to, subject, body)   -> draft id; sending outside Razorpay needs approval
    mock.approve(request_id, source)      only source='human' approves (the button), never reply text;
                                          an approval covers one action, up to the size approved, once
    sizer(slice) -> (debits, rs)          optional: the mock sizes the slice itself, so a caller cannot
                                          under-state a hold to dodge approval
    mock.revoke(...)                      always raises: the agent never revokes a mandate

Run `python razorpay_mock.py serve` for the same actions over HTTP on 127.0.0.1:8787. The HTTP API has no
approve endpoint: approval is a person pressing a button, never an API call an agent could make.
"""
import itertools
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

import pandas as pd

import safety

_ids = itertools.count(1)


class RazorpayMock:
    def __init__(self, clock=lambda: pd.Timestamp.now(), sizer=None):
        self.clock, self.guard, self.sizer = clock, safety.Guard(), sizer
        self.holds, self.emails, self.approvals, self.log = {}, {}, {}, []

    def _log(self, what, **kw):
        self.log.append(dict(at=str(self.clock()), what=what, **kw))

    def request_approval(self, action, debits=0, rs=0.0, ref=None):
        rid = f'apr_{next(_ids)}'
        self.approvals[rid] = dict(action=action, debits=debits, rs=rs, ref=ref, approved=False, source=None)
        self._log('approval_requested', id=rid, action=action, debits=debits, rs=rs)
        return rid

    def approve(self, rid, source):
        a = self.approvals[rid]
        if source != 'human':
            self._log('approval_refused', id=rid, source=source)
            raise safety.SafetyError('only the approve button approves; text in a reply or email approves nothing')
        a.update(approved=True, source='human', at=str(self.clock()))
        self._log('approved', id=rid)

    def _gated(self, action, debits, rs, approval_id, ref=None):
        if not self.guard.needs_approval(action, debits, rs):
            return
        appr = self.approvals.get(approval_id) if approval_id else None
        self.guard.check_approved(action, debits, rs, appr)
        # the approval must be for this action, at least this size, this email, and unused
        if appr['action'] != action or debits > appr['debits'] or rs > appr['rs'] or \
                (ref is not None and appr.get('ref') != ref) or appr.get('used'):
            self._log('approval_mismatch', id=approval_id, action=action, debits=debits, rs=rs)
            raise safety.SafetyError(f'approval {approval_id} does not cover this {action} '
                                     f'({debits} debits, Rs {rs:,.0f}) or was already used')
        appr['used'] = True

    def set_hold(self, slice_, debits, rs, approval_id=None, kind='HOLD'):
        if not slice_ or not any(v not in (None, '', [], ()) for v in dict(slice_).values()):
            raise safety.SafetyError('a hold needs a named slice; an empty slice would hold every debit')
        if self.sizer is not None:                 # never trust the caller's count
            n, r = self.sizer(slice_)
            debits, rs = max(debits, n), max(rs, r)
        self._gated(kind.lower(), debits, rs, approval_id)
        hid = f'hold_{next(_ids)}'
        self.holds[hid] = dict(slice=slice_, debits=debits, rs=rs, kind=kind, start=self.clock(), state='active')
        self._log(kind.lower(), id=hid, slice=slice_, debits=debits)
        return hid

    def stop(self, slice_, debits, rs, approval_id=None):
        return self.set_hold(slice_, debits, rs, approval_id, kind='STOP')

    def tick(self):
        """Auto-release holds older than 48h."""
        for hid, h in self.holds.items():
            if h['state'] == 'active' and h['kind'] == 'HOLD' and self.guard.hold_expired(h['start'], self.clock()):
                h['state'] = 'released_48h'
                self._log('auto_release_48h', id=hid)

    def _active_hold(self, hold_id):
        h = self.holds.get(hold_id)
        if h is None or h['state'] != 'active' or h['kind'] != 'HOLD':
            raise safety.SafetyError(f'{hold_id} is not an active hold')
        return h

    def canary(self, hold_id):
        h = self._active_hold(hold_id)
        t = pd.Timestamp(self.clock())
        sec = (t - t.normalize()).total_seconds()
        when = t.normalize() + pd.Timedelta(seconds=float(safety.next_allowed([sec])[0]))
        n = self.guard.canary_size(h['debits'])
        h['canary'] = dict(size=n, at=str(when))
        self._log('canary', id=hold_id, size=n, present_at=str(when))
        return n, when

    def release(self, hold_id, canary_failures, fault_failures):
        h = self._active_hold(hold_id)
        if 'canary' not in h:
            raise safety.SafetyError('no release without a canary')
        if pd.Timestamp(self.clock()) < pd.Timestamp(h['canary']['at']) + pd.Timedelta(minutes=30):
            raise safety.SafetyError('canary results are not back yet (presented at '
                                     f"{h['canary']['at']}, results 30 min later)")
        if not 0 <= fault_failures <= canary_failures <= h['canary']['size']:
            raise safety.SafetyError('canary counts do not add up')
        h['canary']['result'] = dict(failures=canary_failures, fault_failures=fault_failures)
        if self.guard.canary_ok(h['canary']['size'], canary_failures, fault_failures):
            h['state'] = 'released'
            self._log('release', id=hold_id)
            return True
        self._log('release_refused', id=hold_id, canary_failures=canary_failures, fault_failures=fault_failures)
        return False

    def draft_email(self, to, subject, body):
        eid = f'mail_{next(_ids)}'
        self.emails[eid] = dict(to=to, subject=subject, body=body, sent=False)
        self._log('draft_email', id=eid, to=to)
        return eid

    @staticmethod
    def is_internal(to):
        """Only the internal ticket queue or an exact @razorpay.com address is inside. A prefix check would let
        'razorpay.support@evil.example' or 'razorpayx@gmail.com' through."""
        to = str(to).strip().lower()
        return to == 'razorpay-internal' or (to.count('@') == 1 and to.split('@')[1] == 'razorpay.com')

    def send_email(self, eid, approval_id=None):
        e = self.emails[eid]
        if not self.is_internal(e['to']):
            self._gated('email_outside', 0, 0, approval_id, ref=eid)
        e['sent'] = True
        self._log('send_email', id=eid, to=e['to'])

    def revoke(self, *a):
        self._log('revoke_refused')
        return self.guard.revoke(*a)


class _Handler(BaseHTTPRequestHandler):
    mock = RazorpayMock()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
        name = self.path.strip('/')
        try:
            if name not in ('set_hold', 'stop', 'canary', 'release', 'draft_email', 'send_email', 'request_approval',
                            'revoke'):                      # no 'approve': only a person's button approves
                raise KeyError(name)
            out = getattr(self.mock, name)(**body)
            code, res = 200, {'ok': True, 'result': out if isinstance(out, (str, int, bool, type(None))) else str(out)}
        except safety.SafetyError as e:
            code, res = 409, {'ok': False, 'blocked_by_safety': str(e)}
        except Exception as e:  # noqa: BLE001 - a demo server answers every error as JSON
            code, res = 400, {'ok': False, 'error': repr(e)}
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', 'http://127.0.0.1:8787')
        self.end_headers()
        self.wfile.write(json.dumps(res).encode())

    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(self.mock.log[-50:]).encode())


if __name__ == '__main__' and sys.argv[1:] == ['serve']:
    print('Razorpay mock on http://127.0.0.1:8787 (local only, no real Razorpay)')
    HTTPServer(('127.0.0.1', 8787), _Handler).serve_forever()

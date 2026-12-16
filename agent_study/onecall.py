"""One-call mode: gather the evidence with the agent's own tools, then ask the model once.

Why: the tool loop (agent.run) costs 10-15 model requests per case. Here the code runs a fixed set of the same
read-only tools at the decision time, packs the results into one evidence bundle, and the model answers once
with a JSON object (owner, hold, route, confidence, evidence, and the evidence email). About 10x fewer tokens.
What it gives up: the model cannot choose its own drill-downs. Say so in the write-up.

Backends (all share .complete(system, user, schema) -> (answer dict, meta dict)):
  ProPlan('sonnet')   Claude Code in print mode (`claude -p`) on the user's own Claude subscription: no API
                      bill. Needs a one-time `/login` in that CLI. Usage limits of the plan apply; when one is
                      hit the run stops (StopRun) and resumes from the harness cache on the next start.
  ApiOneCall(model)   the Claude API with structured outputs (paid; RAIL_AGENT_ALLOW_PAID=1).
  StandInOneCall()    offline: answers with the rules / the reply parser. Tests the plumbing only.

Labels are never read here: the bundle comes from agent.Tools, which reads only the case tables up to `now`.
"""
import glob
import json
import os
import shutil
import subprocess
import tempfile
import time

import pandas as pd

import agent
import rules

DRILL_DIMS = ['bank', 'app', 'merchant', 'attempt_no', 'cohort', 'kind', 'amount_band', 'amount_type', 'reg_flow',
              'registration_day', 'notif_ref_format', 'payee_psp', 'hour']
MAX_BUNDLE_CHARS = 60_000

ONECALL_SYSTEM = agent.SYSTEM_CORE + """

You do not call tools here. The gateway's tools were already run for you at the decision time; their results are
in the evidence bundle (JSON). Read all of it and find the one explanation that fits all of the evidence: which
dimension the failures concentrate on (drilldown: failing vs attempts vs usual_share), what changed and when (inbox,
downtimes, ops log, token events, notification timeline), and whether other merchants, banks or apps are hit
(network). If you route to a party (BANK, PSP, NPCI, MERCHANT or INTERNAL), write the evidence email in `email`;
otherwise set email.to_party to NONE and leave its text empty. If your confidence is below 0.6, set route HUMAN.
Answer only with the JSON object the schema asks for."""

DECISION_SCHEMA = dict(
    type='object', additionalProperties=False,
    required=['owner', 'hold', 'route', 'confidence', 'evidence', 'email'],
    properties=dict(
        owner=dict(type='string', enum=agent.OWNERS), hold=dict(type='string', enum=agent.HOLDS),
        route=dict(type='string', enum=agent.ROUTES), confidence=dict(type='number'),
        evidence=dict(type='array', items=dict(type='string')),
        email=dict(type='object', additionalProperties=False, required=['to_party', 'name', 'subject', 'body'],
                   properties=dict(to_party=dict(type='string', enum=['NONE', 'MERCHANT', 'BANK', 'PSP', 'NPCI', 'INTERNAL']),
                                   name=dict(type='string'), subject=dict(type='string'), body=dict(type='string')))))

REPLY_ONECALL_SYSTEM = agent.REPLY_SYSTEM.replace('Call log_reply exactly once.',
                                                  'Answer only with the JSON object the schema asks for.')
REPLY_SCHEMA = dict(type='object', additionalProperties=False, required=['next_action', 'confidence', 'reason'],
                    properties=dict(next_action=dict(type='string', enum=agent.NEXT_ACTIONS),
                                    confidence=dict(type='number'), reason=dict(type='string')))


class StopRun(RuntimeError):
    """Not logged in, or the plan's usage limit was hit: stop now, resume later (finished cases are cached)."""


# ---------------------------------------------------------------------------------------------------
# evidence bundle

def bundle(C, groups, X):
    """The fixed tool calls for the biggest alert group, at its first alert. Returns (bundle dict, trace)."""
    g = groups[0]
    now, k = g['at'], g['key']
    T = agent.Tools(C, groups, X, now)
    trace = []

    def call(name, **kw):
        out = T.call(name, kw)
        trace.append(dict(tool=name, input=kw, output_chars=len(json.dumps(out, default=str))))
        return out
    b = dict(alert=f"Alert group {k} ({g['kind']}) fired at {now}.", alert_groups=call('list_alerts'),
             cell=call('cell_evidence', group_key=k))
    if g['kind'] == 'FAILURES':
        b['drilldown'] = {d: call('drilldown', group_key=k, dimension=d)[:8] for d in DRILL_DIMS}
        b['notification_timeline'] = call('pdn_timeline', group_key=k)
        b['token_events'] = call('token_events', group_key=k)
        net = {'all banks': call('network', dimension='all', value='')}
        cell = b['cell'] if isinstance(b['cell'], dict) else {}
        for dim in ('bank', 'app'):
            top = sorted((cell.get(dim + 's') or {}).items(), key=lambda kv: -kv[1])[:2]
            for v, _ in top:
                net[f'{dim} {v}'] = call('network', dimension=dim, value=str(v))
        b['network_success_vs_usual'] = net
        b['samples'] = call('sample_ids', group_key=k)
    else:
        b['gap_evidence'] = call('gap_evidence', group_key=k)
    IN = C['IN']
    IN = IN[(IN['at'] <= now) & (IN['at'] >= now - pd.Timedelta(days=3))].tail(15)
    b['inbox_last_3_days'] = [dict(at=str(r['at']), sender=r.sender, subject=agent.untrusted(r.subject),
                                   body=agent.untrusted(r.body)) for _, r in IN.iterrows()]
    b['downtimes'] = call('downtimes')
    b['ops_log'] = call('ops_log')[-15:]
    if len(json.dumps(b, default=str)) > MAX_BUNDLE_CHARS and 'drilldown' in b:     # keep the prompt small
        b['drilldown'] = {d: rows[:4] for d, rows in b['drilldown'].items()}
    return b, trace


# ---------------------------------------------------------------------------------------------------
# backends

def find_cli():
    """The Claude Code executable: $RAIL_CLAUDE_CLI, `claude` on PATH, or the newest one the desktop app installed."""
    if os.environ.get('RAIL_CLAUDE_CLI'):
        return os.environ['RAIL_CLAUDE_CLI']
    w = shutil.which('claude')
    if w:
        return w
    base = os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Claude-Data')
    hits = glob.glob(os.path.join(base, '*', 'claude-code', '*', '*', 'claude.exe'))
    return max(hits, key=os.path.getmtime) if hits else None


class ProPlan:
    """`claude -p` on the user's Claude subscription. No tools, no session saved, structured JSON output."""

    def __init__(self, model='sonnet', timeout_s=300):
        self.exe = find_cli()
        if not self.exe:
            raise StopRun('Claude Code CLI not found: set RAIL_CLAUDE_CLI to the path of claude.exe')
        self.model, self.timeout_s = model, timeout_s
        self.name = f'pro:{model}'
        self.calls, self.api_equiv_usd = 0, 0.0
        self.cwd = tempfile.mkdtemp(prefix='railagent_')       # an empty folder: no project files in context

    def complete(self, system, user, schema):
        cmd = [self.exe, '-p', '--output-format', 'json', '--tools', '', '--model', self.model,
               '--no-session-persistence', '--strict-mcp-config', '--json-schema', json.dumps(schema),
               '--system-prompt', system]
        t0 = time.time()
        try:
            r = subprocess.run(cmd, input=user, capture_output=True, text=True, encoding='utf-8', cwd=self.cwd,
                               timeout=self.timeout_s)
        except subprocess.TimeoutExpired as e:
            raise agent.AgentFailure(f'claude -p timed out after {self.timeout_s}s') from e
        self.calls += 1
        try:
            j = json.loads(r.stdout)
        except json.JSONDecodeError:
            msg = (r.stdout + r.stderr)[-500:]
            if 'limit' in msg.lower():
                raise StopRun(f'plan usage limit: {msg}')
            raise agent.AgentFailure(f'claude -p gave no JSON (rc {r.returncode}): {msg}')
        msg = str(j.get('result', ''))
        if j.get('is_error'):
            low = msg.lower()
            if 'not logged in' in low or '/login' in low:
                raise StopRun('Claude Code is not logged in: run it once in a terminal and type /login')
            if 'limit' in low or 'rate' in low or 'credit' in low:
                raise StopRun(f'plan usage limit reached: {msg[:300]}')
            raise agent.AgentFailure(f'claude -p error: {msg[:300]}')
        ans = j.get('structured_output')
        if ans is None:
            try:
                ans = json.loads(msg)
            except json.JSONDecodeError as e:
                raise agent.AgentFailure('no structured output') from e
        cost = float(j.get('total_cost_usd') or 0.0)       # what the API would have charged; not billed on a plan
        self.api_equiv_usd += cost
        u = j.get('usage') or {}
        return ans, dict(api_equiv_usd=cost, seconds=round(time.time() - t0, 1),
                         tokens=int(u.get('input_tokens', 0)) + int(u.get('output_tokens', 0))
                         + int(u.get('cache_read_input_tokens', 0)) + int(u.get('cache_creation_input_tokens', 0)))


class ApiOneCall:
    """The Claude API, one structured-output request per case (paid; same opt-in and budget as agent.Claude)."""

    def __init__(self, model='claude-opus-5-5', effort='medium', http_client=None):
        self.c = agent.Claude(model, effort, http_client=http_client)
        self.name = self.c.name

    @property
    def spent(self):
        return self.c.spent

    def complete(self, system, user, schema):
        c = self.c
        if c.spent >= c.budget:
            raise agent.BudgetExceeded(f'spend cap reached: ${c.spent:.2f} of ${c.budget:.2f}')
        kw = dict(model=c.name, max_tokens=16000, system=system, messages=[{'role': 'user', 'content': user}],
                  output_config={'effort': c.effort, 'format': {'type': 'json_schema', 'schema': schema}})
        if c.name in ('claude-opus-5-5', 'claude-sonnet-5-5'):
            resp = c.client.beta.messages.create(betas=['server-side-fallback-2026-07-01'], fallbacks='default', **kw)
        else:
            resp = c.client.messages.create(**kw)
        cost = c._price(resp.usage)
        with c._lock:
            c.spent += cost
            c.requests += 1
        if resp.stop_reason == 'refusal':
            raise agent.AgentFailure('refusal')
        text = next((b.text for b in resp.content if b.type == 'text'), '')
        try:
            ans = json.loads(text)
        except json.JSONDecodeError as e:
            raise agent.AgentFailure('no JSON in the answer') from e
        u = resp.usage
        return ans, dict(cost_usd=cost, tokens=int(u.input_tokens) + int(u.output_tokens))


class StandInOneCall:
    """Offline: the rules' decision and the parser's reply reading, in the one-call answer format."""

    name = 'standin'

    def complete(self, system, user, schema):
        raise NotImplementedError('the stand-in answers in decide() and read_reply() directly')


def backend_for(name, effort='medium'):
    if name == 'standin':
        return StandInOneCall()
    if name.startswith('pro:'):
        return ProPlan(name.split(':', 1)[1])
    return ApiOneCall(agent.ALIASES.get(name, name), effort)


# ---------------------------------------------------------------------------------------------------

def decide(C, groups, X, backend):
    """One-call decision for the biggest alert group. Returns (Decision, info) like agent.run."""
    if not groups:
        return rules.Decision(rule='no incident'), dict(trace=[], calls=0, tokens=0, fallback=False)
    g = groups[0]
    now = g['at']
    b, trace = bundle(C, groups, X)
    info = dict(trace=trace, calls=1, tokens=0, cost_usd=0.0, api_equiv_usd=0.0, fallback=False, drafts={},
                bundle_chars=len(json.dumps(b, default=str)))
    try:
        if isinstance(backend, StandInOneCall):
            d = rules.decide(C, groups, X)
            ans = dict(owner=d.owner, hold=d.hold, route=d.route, confidence=.9, evidence=[d.rule],
                       email=dict(to_party='NONE', name='', subject='', body=''))
            meta = {}
        else:
            user = json.dumps(dict(evidence_bundle=b), default=str)
            ans, meta = backend.complete(ONECALL_SYSTEM, user, DECISION_SCHEMA)
        info.update(tokens=meta.get('tokens', 0), cost_usd=meta.get('cost_usd', 0.0),
                    api_equiv_usd=meta.get('api_equiv_usd', 0.0), seconds=meta.get('seconds'))
        if ans.get('owner') not in agent.OWNERS or ans.get('hold') not in agent.HOLDS or ans.get('route') not in agent.ROUTES:
            raise agent.AgentFailure('invalid label')
        conf = float(ans.get('confidence') or 0)
        route = 'HUMAN' if conf < .6 else ans['route']
        d = rules.Decision(ans['owner'], ans['hold'], route, f'agent one-call ({backend.name})', at=now,
                           confidence=conf, evidence=dict(cited=ans.get('evidence', [])), group=g)
        if isinstance(backend, StandInOneCall):
            d.at, d.group = rules.decide(C, groups, X).at, g          # the stand-in copies the rules, timing included
        em = ans.get('email') or {}
        if em.get('to_party') not in (None, '', 'NONE') and str(em.get('body', '')).strip():
            info['drafts'] = {'draft_1': dict(to=agent.directory_address(em['to_party'], em.get('name', '')),
                                              subject=em.get('subject', ''), body=em['body'])}
        trace.append(dict(tool='log_decision', input=dict(ans, draft_email_id='draft_1' if info['drafts'] else '')))
        return d, info
    except Exception as e:  # noqa: BLE001 - same fallback rule as the tool loop (SPEC Section 7)
        if isinstance(e, StopRun) or agent._fatal(e) or (agent.STRICT and not isinstance(e, agent.AgentFailure)):
            raise
        d = rules.decide(C, groups, X)
        d.rule = f'fallback after {e!r}: rules action, flagged for a human'
        d.evidence = dict(flag='HUMAN')
        info.update(fallback=True, error=repr(e))
        return d, info


def read_reply(backend, text, ticket):
    """One-call reply reading. Returns (next_action, info) like agent.read_reply."""
    if isinstance(backend, StandInOneCall):
        return agent.read_reply(agent.ReplyStandIn(), text, ticket)
    payload = dict(ticket=dict(owner=ticket.get('owner'), route=ticket.get('route'),
                               names=list(ticket.get('names', [])), evidence_sent=bool(ticket.get('evidence_sent'))),
                   reply=agent.untrusted(text))
    try:
        ans, meta = backend.complete(REPLY_ONECALL_SYSTEM, json.dumps(payload), REPLY_SCHEMA)
        if ans.get('next_action') not in agent.NEXT_ACTIONS:
            raise agent.AgentFailure('invalid next action')
        act = 'HUMAN' if float(ans.get('confidence') or 0) < .6 else ans['next_action']
        return act, dict(fallback=False, confidence=ans.get('confidence'), reason=ans.get('reason', ''), **meta)
    except Exception as e:  # noqa: BLE001
        if isinstance(e, StopRun) or agent._fatal(e) or (agent.STRICT and not isinstance(e, agent.AgentFailure)):
            raise
        _, act, _ = rules.parse_reply(text, dict(names=ticket.get('names', []), evidence_sent=ticket.get('evidence_sent')))
        return act, dict(fallback=True, error=repr(e))

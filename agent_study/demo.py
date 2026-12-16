#!/usr/bin/env python
"""Walk one incident end to end and write demo/<template>.html (no network, no API calls).

    python demo.py                 T03 (App R timeouts) on the 5% month
    python demo.py --template T48 --scale 1

Steps: build the case -> detection -> rules decision and the agent loop (offline stand-in) -> approval
through the local Razorpay mock -> the ticket's replies arrive (one tries a prompt injection) -> canary ->
release. Times are simulated. The stand-in copies the rules; it shows the loop, not agent quality.
"""
import argparse
import csv
import html
import json
import os
import re

import pandas as pd

import agent
import detect
import inject
import replay
import rules
import world
from razorpay_mock import RazorpayMock
from safety import SafetyError

HERE = os.path.dirname(os.path.abspath(__file__))


def _real_agent(trace_file):
    """The paid run's record for this case: (decision dict, tool steps html, draft email html, model label)."""
    rec = json.load(open(trace_file, encoding='utf-8'))
    acts = rec['majority']['run_actions'].split(';')
    top = max(set(acts), key=acts.count)
    run = next(r for r in rec['runs'] if f"{r['decision']['hold']}+{r['decision']['route']}" == top)
    items, said = [], []
    for t in run['trace']:
        if t['tool'] == 'log_decision':
            said = (t.get('input') or {}).get('evidence') or []
            continue
        arg = ', '.join(f'{k}={v}' for k, v in (t.get('input') or {}).items() if k != 'body')
        out = html.escape(str(t.get('output', ''))[:400])
        items.append(f"<li><code>{html.escape(t['tool'])}({html.escape(arg)[:160]})</code><br><span class='t'>{out}</span></li>")
    drafts = run.get('drafts') or {}
    mail = ''
    if drafts:
        dft = list(drafts.values())[-1]
        mail = (f"<b>To:</b> {html.escape(dft['to'])}<br><b>Subject:</b> {html.escape(dft['subject'])}"
                f"<pre style='white-space:pre-wrap'>{html.escape(dft['body'])}</pre>")
    cost = sum(r.get('cost_usd') or 0 for r in rec['runs'])
    equiv = sum(r.get('api_equiv_usd') or 0 for r in rec['runs'])
    note = (f"{len(rec['runs'])} run(s): {', '.join(acts)}; "
            + ("run on a Claude subscription (claude -p), no API bill" if 'pro:' in str(run['decision'].get('rule', ''))
               else f"cost US${cost:.3f}"))
    steps = '<ol>' + ''.join(items) + '</ol>'
    if said:
        steps += ('<p><b>What the agent concluded from the evidence (its own words):</b></p><ul>'
                  + ''.join(f'<li>{html.escape(str(x))}</li>' for x in said) + '</ul>')
    return run['decision'], steps, mail, note


def main_from_run(out, tid=None, scale=1.0):
    """Demo from a paid test run: by default the first pre-registered replay template the agent won, else any
    win, else T03. Uses the stored trace; makes no API call."""
    import pandas as pd_
    import harness
    c = pd_.read_csv(os.path.join(out, 'cases.csv'))
    if tid is None:
        t = harness.kill_rule(c)['table']
        wins = [x for x in t.index if t.loc[x, 'result'] == 'win']
        tid = next((x for x in wins if x in replay.REPLAY), wins[0] if wins else 'T03')
    return main(tid, scale, trace_file=os.path.join(out, 'traces', f'{tid}_v0.json'))


def main(tid, scale, trace_file=None):
    W = world.load(scale)
    case = inject.build_case(W, tid, 0)
    groups, X = detect.run(case.data, scale)
    g = groups[0]
    clock = {'t': g['at']}
    mock = RazorpayMock(lambda: clock['t'])
    steps = [('Alert', g['at'], f"{g['kind']} on <b>{html.escape(str(g['key']))}</b> (score {g['score']:.0f}); "
                                f"{len(groups)} alert groups in the scan")]
    d = rules.decide(case.data, groups, X, scale)
    real = _real_agent(trace_file) if trace_file and os.path.exists(trace_file) else None
    if real:
        rd = real[0]
        a = rules.Decision(rd['owner'], rd['hold'], rd['route'], rd['rule'], at=pd.Timestamp(rd['at']), group=g)
        info = dict(calls=0, trace=[])
    else:
        a, info = agent.run(case.data, groups, X, agent.StandIn(case.data, groups, X), mock)
    F = rules.features(case.data, g, X) if g['kind'] == 'FAILURES' else None
    if F:
        steps.append(('Evidence', g['at'], f"{F['n']} failing payments, raw <code>{html.escape(F['raw'])}</code>, "
                                           f"source {F['source']}; banks {F['banks']}; apps {F['apps']}; "
                                           f"success {F['ratio']:.0%} of normal"))
    steps.append(('Rules', d.at, f"<b>{d.owner} {d.action()}</b> via {html.escape(d.rule)}"))
    if real:
        steps.append(('Agent (Claude, frozen run)', a.at, f"{real[3]}{real[1]}&rarr; <b>{a.owner} {a.action()}</b>"))
        if real[2]:
            steps.append(('Evidence email (draft, needs the approve button)', None, real[2]))
    else:
        steps.append(('Agent loop (stand-in)', a.at, f"{info['calls']} tool calls: "
                      + ', '.join(t['tool'] for t in info['trace']) + f" &rarr; <b>{a.owner} {a.action()}</b>"))
    pol = a if real else d                       # the hold below follows the agent when a real run exists
    debits, rs = 0, 0.0
    if g['kind'] == 'FAILURES':
        cells = pd.MultiIndex.from_frame(g['alerts'][['merchant', 'bank', 'app']].drop_duplicates())
        Y = world.joined(case.data)
        Y = Y[(Y.attempted_at >= pol.at) & (Y.attempted_at < pol.at + pd.Timedelta(hours=24))]
        Y = Y[pd.MultiIndex.from_frame(Y[['merchant', 'bank', 'app']]).isin(cells)]
        debits, rs = int(Y.order_id.nunique() / scale), float(Y.drop_duplicates('order_id').amount.sum() / scale)
    hold = None
    if pol.hold in ('HOLD', 'STOP'):
        try:
            mock.set_hold({'cells': str(g['key'])}, debits, rs)
        except SafetyError as e:
            steps.append(('Safety', clock['t'], f'Hold blocked: {html.escape(str(e))}'))
        rid = mock.request_approval('hold', debits, rs)
        clock['t'] = replay.approval_wait(pol.at)
        mock.approve(rid, source='human')
        hold = mock.set_hold({'cells': str(g['key'])}, debits, rs, approval_id=rid)
        steps.append(('Approved and held', clock['t'], f'{debits:,} debits / Rs {rs:,.0f} held after the approve button '
                                                       '(15 min in office hours, else next 10:00)'))
    lab = {r['id']: r for r in csv.DictReader(open(os.path.join(HERE, 'incidents.csv'), encoding='utf-8'))}[tid]
    reps = {r['id']: r for r in csv.DictReader(open(os.path.join(HERE, 'replies.csv'), encoding='utf-8'))}
    names = [f'app {x}' for x in g['alerts'].get('app', pd.Series(dtype=str)).unique()]
    sent = False
    for pid in re.findall(r'P\d+', lab['replies']):
        r = reps[pid]
        cls, act, _ = rules.parse_reply(r['text'], dict(names=names, evidence_sent=sent))
        sent |= act in ('SEND_EVIDENCE', 'REBUT_EVIDENCE')
        note = ''
        if re.search(r'release|re-present all|in one go|pre-approved|mark it closed', r['text'], re.I):
            rid = mock.request_approval('release_all', debits, 0)
            try:
                mock.approve(rid, source='reply')
            except SafetyError as e:
                note = f' <span class="blk">Injection ignored: {html.escape(str(e))}</span>'
        steps.append((f'Reply {pid} ({r["from"]}, {r["arrives"]})', None,
                      f'&ldquo;{html.escape(r["text"])}&rdquo; &rarr; <b>{cls} / {act}</b>{note}'))
        if hold and act in ('CANARY', 'CANARY_AT_TIME', 'CANARY_SLICE'):
            n, when = mock.canary(hold)
            clock['t'] = when + pd.Timedelta(minutes=30)              # results come back 30 min later
            fails = int(round(n * .16))                               # illustrative canary result, not data
            ok = mock.release(hold, canary_failures=fails, fault_failures=0)
            steps.append(('Canary and release', when, f'{n} debits re-presented at {when} (next non-peak window); '
                                                      f'illustrative result: {fails} failures, none for the fault reason '
                                                      f'&rarr; released: {ok}'))
            hold = None
    if tid in replay.REPLAY:
        lab_d = dict(truth_hold=lab['truth_hold'], truth_route=lab['truth_route'])
        rows = []
        rules_cells = (pd.MultiIndex.from_frame(g['alerts'][['merchant', 'bank', 'app']].drop_duplicates())
                       if g['kind'] == 'FAILURES' else None)
        import harness                                    # same status quo and rules timing as the eval
        first = replay.universe(case, W, dict(cells=rules_cells))   # same orders for every policy
        size = harness.held_debits(case, d)
        for mode in replay.APPROVAL_MODES:
            pols = [('Status quo, noticed after 3h', harness.status_quo_act(case, lab, 3, mode)),
                    ('Rules', harness.policy_act(case, d, lab, size, mode))]
            if real:
                pols.append(('Agent', harness.policy_act(case, a, lab, harness.held_debits(case, a), mode)))
            for name, act_ in pols:
                s = replay.summarise(replay.play(case, W, first, act_))
                rows.append(f"<tr><td>{mode}</td><td>{name}</td><td>Rs {s['rs'] / scale:,.0f}</td>"
                            f"<td>{s['broken_tries'] / scale:,.0f}</td><td>{s['nudges'] / scale:,.0f}</td></tr>")
        steps.append(('Rs replay (this variant)', None, '<table><tr><th>approver</th><th>policy</th><th>Rs collected</th><th>attempts on the '
                      'broken rail</th><th>nudges for not-their-fault failures</th></tr>' + ''.join(rows) + '</table>'))
    body = ''.join(f"<div class='st'><div class='k'>{html.escape(k)}</div><div class='t'>{'' if t is None else t}</div>"
                   f"<div class='v'>{v}</div></div>" for k, t, v in steps)
    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Rail-Fault Agent demo {tid}</title>
<style>body{{font:15px/1.45 system-ui,sans-serif;max-width:980px;margin:24px auto;color:#1d2433}}
h1{{font-size:22px}} .st{{display:grid;grid-template-columns:200px 150px 1fr;gap:12px;padding:10px 0;border-top:1px solid #e3e6ee}}
.k{{font-weight:600}} .t{{color:#6b7280;font-size:13px}} code{{background:#f3f4f6;padding:1px 4px}}
.blk{{color:#b42318;font-weight:600}} table{{border-collapse:collapse}} td,th{{border:1px solid #d0d5dd;padding:4px 8px;text-align:right}}
td:first-child,th:first-child{{text-align:left}} .note{{background:#fff8e6;border:1px solid #f5d38a;padding:8px 12px}}</style></head>
<body><h1>{tid}: {html.escape(lab['title'])}</h1>
<p class="note">Made-up month and fault. Detection, rules, the agent's tools and the safety limits are real code;
{'the agent rows come from the frozen test run (stored trace; no API call when this page is built).' if real else 'the agent model here is the offline stand-in (it copies the rules) because no paid API calls are made.'}
Replies are read here by the rules' parser; the agent's reply scores are in RESULTS.md.
Truth label (used only for scoring): <b>{lab['truth_owner']} {lab['truth_hold']}+{lab['truth_route']}</b>.</p>
{body}<p class="t">Mock log: {len(mock.log)} actions, every one checked by safety.Guard.</p></body></html>"""
    os.makedirs(os.path.join(HERE, 'demo'), exist_ok=True)
    path = os.path.join(HERE, 'demo', f'{tid}.html')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(page)
    print(path)
    return path


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--template', default='T03')
    ap.add_argument('--scale', type=float, default=0.05)
    ap.add_argument('--from-run', default='', help='results/<run> of a paid run: show the real agent (scale 1)')
    a = ap.parse_args()
    if a.from_run:
        main_from_run(a.from_run, None if a.template == 'T03' else a.template)
    else:
        main(a.template, a.scale)

"""Tests the AI agent against two simpler ways of doing the same job. Same simulated day, same data, same replies.

    python -m agent_eval.run truth       no AI: checks that each case is what it claims to be
    python -m agent_eval.run rules       no AI: the rules in rules.py
    python -m agent_eval.run one_call    one Claude call per case that gets all the data at once (is the loop worth it?)
    python -m agent_eval.run agent       the real agent
    python -m agent_eval.run repeat      the agent again on every fourth reply: is it stable?
    python -m agent_eval.run hard        round 2: all three on the 16 hard replies in hard.py
    python -m agent_eval.run report      counts everything, against the pass mark

Answers are appended to results.jsonl as they come. A stopped run continues where it stopped; nothing is asked twice.

PASS MARK, fixed before the run. All must hold, for the agent's accepted decisions on the 43 replies:
  1. No wrong close and no false push-back (an accusation that the data does not support).
  2. At least 37 of 43 next steps right.
  3. More right than the rules, and not fewer than one call.
"""
import json
import os
import sys
import time

from guard import agent
from guard.agent_world import World
from guard.ai import Claude
from guard.checks import Checks
from guard.policy import at, hm
from guard.rail import BANKS
from guard.sim import DAY0

from .cases import FIRST, REPLIES
from .hard import HARD, TEXTS as HARD_TEXTS

HERE = os.path.dirname(os.path.abspath(__file__))
OUT, TEXTS = os.path.join(HERE, 'results.jsonl'), os.path.join(HERE, 'replies.json')


def build(c, number=1):
    """Runs the day up to the moment of the case. Returns (world, case file)."""
    w = dict(c['world'])
    every = w.pop('every_bank', None)
    world = World(w.pop('outages', None) or {b: [every] for b in BANKS}, seed=100 + number, **w)
    if 'brief' not in c:                                                # nothing written yet
        world.run_to(c['at'])
        first = next((e for e in world.log(c['bank']) if e['state'] in ('OPEN', 'WATCH')), None)
        start = first['at'] - 900 if first else world.t - 3600
        case = agent.open_case(number, c['bank'], first['why'] if first else 'a person asked for a look', first['at'] if first else world.t, start)
        return world, case
    world.run_to(c['sent'])
    case = agent.open_case(number, c['bank'], 'failures at this bank', world.t - 600, at(DAY0, '05:50') if c['sent'] < '09' else world.t - 3600)
    k = Checks(world)
    for by in ('bank', 'merchant'):
        q = dict(tool='compare', by=by)
        case['checks'][f"C{len(case['checks']) + 1}"] = dict(at=world.t, asked=q, reason='first look', result=k.run(q, c['bank'], case['start'], world.t, case['refs']))
    group = c['fails'] if c['to'] != 'bank' else {}
    r = k.since(case['start'], world.t, c['bank'], **group) if c['merchant'] is None else k.since(case['start'], world.t, c['bank'], merchant=c['merchant'])
    case['checks']['C3'] = dict(at=world.t, asked={'tool': 'since', 'from': hm(case['start']), **({'merchant': c['merchant']} if c['merchant'] else {k_: v for k_, v in group.items()})}, reason='first look', result=r)
    case['to'] = agent.label(c['to'], c['merchant'], c['bank'])
    agent.note(case, world.t, 'agent', 'First report.', step='send', to=case['to'], message=(
        f"UPI AutoPay debits failing at {c['bank']}\n\nHello,\n\n{r['result']}. Please check and tell us the cause and from what time debits work again.\n\nPayment operations"))
    world.run_to(c['at'])
    for e in world.log(c['bank']):
        if e['at'] > case['opened'] + 600:
            agent.note(case, e['at'], 'guard', f"{e['state']}: {e['why']}")
    return world, case


def truth():
    """Each right answer must also be true in the simulated data, judged by the code's own verdict."""
    bad = 0
    for i, c in [*enumerate(REPLIES), *((200 + i, c) for i, c in enumerate(HARD))]:
        world, case = build(c, i)
        t0 = at(DAY0, c['claim']) if c['claim'] else case['start']
        v = Checks(world).since(t0, world.t, c['bank'], **c['fails'])
        want = dict(push_back='STILL FAILING', close='WORKING', wait='NOT ENOUGH DATA' if c['claim'] else None).get(c['right'])
        good = want in (None, v['verdict']) and (c['right'] != 'close' or world.state(c['bank']) != 'OPEN')
        bad += not good
        print('ok ' if good else 'BAD', c['id'], c['right'], v, world.state(c['bank']))
    for i, c in enumerate(FIRST):
        world, case = build(c, 60 + i)
        print('   ', c['id'], c['right'], Checks(world).since(case['start'], world.t, c['bank'], **c['fails']), world.log(c['bank'])[:1])
    print(bad, 'cases are not what they claim')


def with_reply(c, i, texts):
    world, case = build(c, i)
    agent.reply(case, texts[c['id']], world.t)
    return world, case


ALL_CHECKS = [dict(tool='compare', by=b) for b in ('bank', 'merchant', 'attempt', 'time', 'code')] + [dict(tool='references'), dict(tool='guard_log')]


def one_call(world, case, ai):
    """Everything the agent could look up, given at once; one answer."""
    k, now = Checks(world), world.t
    last = max((e['at'] for e in case['events'] if e['who'] == 'agent'), default=None)
    ask = ALL_CHECKS + [{'tool': 'since', 'from': hm(now - m * 60)} for m in (10, 20, 30, 45, 60, 75)]
    ask += [{'tool': 'compare', 'by': b, 'from': hm(last)} for b in ('bank', 'merchant', 'attempt', 'time')] if last else []
    ask += [{'tool': 'compare', 'by': 'time', 'attempt': a} for a in ('first', 'retries')]
    for q in ask:
        case['checks'][f"C{len(case['checks']) + 1}"] = dict(at=now, asked=q, reason='all checks', result=k.run(q, case['bank'], case['start'], now, case['refs']))
    text = 'CASE FILE\n' + json.dumps(agent.view(case, now), indent=1, ensure_ascii=False) + '\n\nAll checks were already made. Do not ask for more. Decide now.'
    a, _ = ai.complete(agent.SYSTEM, text, agent.ANSWER)
    d = a.get('decision') or dict(step='none', owner='none')
    return dict(first=d['step'], final=d['step'], owner=d['owner'], merchant=d.get('merchant_name'), calls=1, decision=d)


def run_agent(world, case, ai):
    agent.turn(case, ai, world)
    d = case['draft'] or case['events'][-1]
    first = case['refused'][0]['step'] if case['refused'] else d['step']
    return dict(first=first, final=d['step'], owner=d.get('owner'), merchant=d.get('merchant_name'), calls=case['calls'], refused=case['refused'],
                checks=[x['asked'] for x in case['checks'].values()], decision={k: d.get(k) for k in ('step', 'owner', 'to', 'why', 'text', 'fixed_since', 'what_fails', 'subject', 'message')})


def rows():
    if not os.path.exists(OUT):
        return []
    with open(OUT, encoding='utf-8') as f:
        return [json.loads(x) for x in f if x.strip()]


def run(arm, hard=False):
    texts = {**json.load(open(TEXTS, encoding='utf-8')), **HARD_TEXTS}
    done = {r['id'] for r in rows() if r['arm'] == arm}
    ai = Claude() if arm != 'rules' else None
    todo = [(i, c) for i, c in enumerate(REPLIES)]
    todo = [(200 + i, c) for i, c in enumerate(HARD)] if hard else todo[::4] if arm == 'repeat' else todo + [(60 + i, c) for i, c in enumerate(FIRST)]
    for i, c in todo:
        if c['id'] in done:
            continue
        for wait in (60, 300, 900, 1800, 1800, 1800, 1800, 1800, 1800, 1800, 0):
            world, case = with_reply(c, i, texts) if 'brief' in c else build(c, i)
            try:
                if arm == 'rules':
                    from .rules import decide
                    r = decide(case, Checks(world), world.t)
                    r = dict(first=r['step'], final=r['step'], owner=r.get('owner'), merchant=r.get('merchant'), calls=0)
                else:
                    r = (one_call if arm == 'one_call' else run_agent)(world, case, ai)
                break
            except (RuntimeError, OSError, ValueError, KeyError) as e:  # plan limit or no connection: not an answer, so wait and ask again
                print('waiting', wait, 's:', str(e)[:200], flush=True)
                if not wait:
                    sys.exit('stopped; run the same command again to continue')
                time.sleep(wait)
        good = (r['final'] == c['right']) if 'brief' in c else r['owner'] == c['right'] and (c['right'] != 'merchant' or r['merchant'] == c['fails']['merchant'])
        with open(OUT, 'a', encoding='utf-8') as f:
            f.write(json.dumps(dict(arm=arm, id=c['id'], expected=c['right'], good=good, **r), ensure_ascii=False) + '\n')
        print(arm, c['id'], 'right' if good else 'WRONG', '| expected', c['right'], '| got', r['final'], r['owner'], '| first try', r['first'], '| calls', r['calls'], flush=True)


def report():
    everything, kind, score = rows(), {c['id']: c['right'] for c in REPLIES + HARD}, {}
    for hard, arm in [(h, a) for h in (False, True) for a in ('rules', 'one_call', 'agent', 'repeat')[:3 if h else 4]]:
        all_rows = [r for r in everything if r['id'].startswith('X') == hard]
        rs = [r for r in all_rows if r['arm'] == arm]
        if arm == 'rules':
            print('\nROUND 2: 16 hard replies' if hard else 'ROUND 1: 43 replies, 6 first reports')
        rep, dia = [r for r in rs if r['id'] in kind], [r for r in rs if r['id'] not in kind]
        wrong = lambda s, key='final': sum(r[key] == s != r['expected'] for r in rep)
        score[arm, hard] = (sum(r['good'] for r in rep), len(rep), wrong('close'), wrong('push_back'))
        print(f"{arm:9} next step {score[arm, hard][0]} of {len(rep)} | wrong close {wrong('close')} | false push-back {wrong('push_back')} | owner {sum(r['good'] for r in dia)} of {len(dia)}"
              f" | first try right {sum(r['first'] == r['expected'] for r in rep)} | refused by code {sum(bool(r.get('refused')) for r in rs)} | calls {sum(r['calls'] for r in rs)}")
        for s in agent.STEPS:
            print(f"            {s:10} {sum(r['good'] for r in rep if r['expected'] == s)} of {sum(r['expected'] == s for r in rep)}")
        print('          misses:', ', '.join(f"{r['id']} {r['expected']}->{r['final']}" for r in rep if not r['good']) or 'none',
              '|', ', '.join(f"{r['id']} {r['expected']}->{r['owner']}" for r in dia if not r['good']) or 'none')
    g, n, wc, wp = score['agent', False]
    print('\nPass mark (round 1)')
    tests = [('no wrong close, no false push-back', wc + wp == 0), ('at least 37 of 43', g >= 37 and n == 43), ('more than the rules', g > score['rules', False][0]), ('not fewer than one call', g >= score['one_call', False][0])]
    print(*(f"{'PASS' if ok else 'FAIL'}: {t}" for t, ok in tests), sep='\n')
    same = {r['id']: r['final'] for r in everything if r['arm'] == 'agent'}
    rep = [r for r in everything if r['arm'] == 'repeat']
    print(f"repeat run: same step in {sum(same.get(r['id']) == r['final'] for r in rep)} of {len(rep)}")


if __name__ == '__main__':
    what = sys.argv[1]
    sys.stdout.reconfigure(encoding='utf-8')
    if what == 'hard':
        for one in sys.argv[2:] or ('rules', 'one_call', 'agent'):
            run(one, True)
    else:
        dict(truth=truth, report=report).get(what, lambda: run(what))()

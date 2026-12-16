#!/usr/bin/env python
"""One command for the paid eval (SPEC Sections 4, 7, 8). Nothing here runs without RAIL_AGENT_ALLOW_PAID=1.

    python run_eval.py preflight                    free: checks SDK, key, data, tests; prints the cost plan
    python run_eval.py dev   [--models haiku,sonnet,opus] [--budget 15]
                             one run of each model on the 14 dev templates (full-size month); picks the
                             cheapest model within one template of the best (SPEC Section 7); writes freeze.json
    python run_eval.py test  [--runs 3] [--workers 3] [--budget 90]
                             the frozen version on the 46 test templates, 3 runs per case (majority counts),
                             in parallel shards; then the kill rule, eval_runs.md and RESULTS.md
    python run_eval.py all   dev, then test, then the demo

Free route (no API bill): add --pro. Each case is then one `claude -p` call on your Claude subscription
(onecall.py: fixed evidence bundle, one answer), instead of the paid API tool loop. If the plan's usage limit
is hit, the run stops; run the same command again later and it carries on from the cached cases.
    python run_eval.py dev  --pro                    (Opus only)
    python run_eval.py test --pro --runs 1

Protocol guards:
  - freeze.json records the model, the SHA-256 of agent.py (prompt + tools) and of both label files. `test`
    refuses to run if agent.py changed after the freeze; a change in the labels is allowed but logged as
    post-hoc, so results can be rescored and the change is visible.
  - Each shard gets budget / workers; reaching it stops that shard (agent.BudgetExceeded), never a fallback.
  - RAIL_AGENT_STRICT=1 on dev: any API or code error stops the run instead of turning into a tie.
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import subprocess
import sys
import time

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
MODELS = {'haiku': 'claude-haiku-5-5', 'sonnet': 'claude-sonnet-5-5', 'opus': 'claude-opus-5-5'}
FREEZE = os.path.join(HERE, 'freeze.json')
EVAL_LOG = os.path.join(HERE, 'eval_runs.md')
DEV_RUN, TEST_RUN = 'paid_dev_{m}', 'paid_test'
SCALE = '1'
REPORT_DEST = HERE


def rehearse_mode():
    """--rehearse: the whole pipeline for free (stand-in model, 5% month, separate files), to catch crashes first."""
    global FREEZE, EVAL_LOG, DEV_RUN, TEST_RUN, SCALE, REPORT_DEST
    for k in MODELS:
        MODELS[k] = 'standin'
    FREEZE = os.path.join(HERE, 'results', 'rehearse_freeze.json')
    EVAL_LOG = os.path.join(HERE, 'results', 'rehearse_eval_runs.md')
    DEV_RUN, TEST_RUN, SCALE = 'rehearse_dev_{m}', 'rehearse_test', '0.05'
    REPORT_DEST = os.path.join(HERE, 'results', TEST_RUN)
    os.makedirs(os.path.join(HERE, 'results'), exist_ok=True)


def sha(path):
    with open(os.path.join(HERE, path), 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def hashes():
    return {f: sha(f) for f in ('agent.py', 'onecall.py', 'incidents.csv', 'replies.csv')}


def log(text):
    new = not os.path.exists(EVAL_LOG)
    with open(EVAL_LOG, 'a', encoding='utf-8') as f:
        if new:
            f.write('# Eval runs\n\nEvery paid run, in order (SPEC Section 4, step 5). Written by run_eval.py.\n')
        f.write('\n' + text.rstrip() + '\n')
    print(text)


def harness(args_list, env_extra=None, log_path=None):
    env = dict(os.environ, PYTHONIOENCODING='utf-8', **(env_extra or {}))
    cmd = [PY, '-W', 'ignore', os.path.join(HERE, 'harness.py')] + args_list
    with open(log_path or os.devnull, 'w', encoding='utf-8') as lf:
        r = subprocess.run(cmd, cwd=HERE, env=env, stdout=lf, stderr=subprocess.STDOUT)
    if r.returncode:
        tail = open(log_path, encoding='utf-8').read()[-3000:] if log_path else ''
        raise SystemExit(f'harness failed ({" ".join(args_list)}):\n{tail}')


# ---------------------------------------------------------------------------------------------------

def safe_workers(asked, gb_per_process=4.5):
    """Parallel full-size processes that fit in free memory (one full-month process peaks near 4 GB)."""
    try:
        import psutil
        free = psutil.virtual_memory().available / 1e9
    except ImportError:
        return 1
    fit = max(1, int(free // gb_per_process))
    if fit < asked:
        print(f'{free:.1f} GB free: running {fit} process(es) at a time instead of {asked}')
    return min(asked, fit)


def pro_mode():
    """--pro: Claude Code in print mode on the user's subscription; one call per case (onecall.py)."""
    for k in MODELS:
        MODELS[k] = f'pro:{k}'


def pro_check():
    import onecall
    exe = onecall.find_cli()
    if not exe:
        return False, 'Claude Code CLI not found: set RAIL_CLAUDE_CLI to the path of claude.exe'
    try:
        ans, _ = onecall.ProPlan('haiku', timeout_s=120).complete(
            'Answer with the JSON object only.', 'Say ok.',
            dict(type='object', additionalProperties=False, required=['ok'], properties=dict(ok=dict(type='string'))))
        return True, ''
    except onecall.StopRun as e:
        return False, str(e)
    except Exception as e:  # noqa: BLE001
        return False, repr(e)[:300]


def preflight(a):
    ok = True

    def check(name, cond, hint=''):
        nonlocal ok
        print(f"[{'ok' if cond else 'FAIL'}] {name}" + ('' if cond else f'  -> {hint}'))
        ok &= bool(cond)
    pro = getattr(a, 'pro', False)
    if pro:
        good, why = pro_check()
        check('Claude Code signed in on your plan (one tiny test call)', good, why)
    try:
        import anthropic
        check(f'anthropic SDK {anthropic.__version__}', True)
    except ImportError:
        check('anthropic SDK', False, 'pip install anthropic')
    has_key = bool(os.environ.get('ANTHROPIC_API_KEY') or os.environ.get('ANTHROPIC_AUTH_TOKEN')
                   or os.path.isdir(os.path.expanduser('~/.config/anthropic')))
    if not pro:
        check('credentials (ANTHROPIC_API_KEY or an `ant auth login` profile)', has_key,
              'ant auth login   # or set ANTHROPIC_API_KEY')
        check('RAIL_AGENT_ALLOW_PAID=1', os.environ.get('RAIL_AGENT_ALLOW_PAID') == '1', '$env:RAIL_AGENT_ALLOW_PAID = "1"')
    check('full-size month built', os.path.exists(os.path.join(HERE, 'data', 'normal_100pct', 'summary.json')),
          'python sim_normal.py --scale 1')
    t = subprocess.run([PY, '-W', 'ignore', '-m', 'unittest', 'test_pipeline', 'test_safety'], cwd=HERE,
                       capture_output=True, text=True, env=dict(os.environ, PYTHONIOENCODING='utf-8'))
    check('unit tests', t.returncode == 0, t.stderr[-800:])
    if pro:
        print('\nPro route: no API bill. About 2k input tokens per case, one call each; dev = 42 cases + 18 replies '
              'per model, test = 138 cases x runs + 31 replies x runs. If the plan limit stops it, re-run later.')
        return ok
    print('\nCost plan (estimates; the run measures the real figure and stops at the budget):')
    print('  dev, 1 run x 42 cases + 18 replies per model: Haiku ~$0.2, Sonnet ~$3, Opus ~$6')
    print('  test, 3 runs x 138 cases + 31 replies x 3:    Haiku ~$2,   Sonnet ~$30, Opus ~$60')
    print('  Rough: ~10-15 requests and ~60-100k input tokens per case, mostly served from the prompt cache.')
    return ok


def dev(a):
    env = {'RAIL_AGENT_STRICT': '1'}
    res, per_model_budget = {}, a.budget / len(a.models)
    def one(m):
        run = DEV_RUN.format(m=m)
        t0 = time.time()
        harness(['--scale', SCALE, '--split', 'dev', '--agent', MODELS[m], '--agent-runs', '1', '--no-replay',
                 '--effort', a.effort, '--run', run],
                dict(env, RAIL_AGENT_BUDGET_USD=str(per_model_budget)),
                os.path.join(HERE, 'results', f'{run}.log'))
        c = pd.read_csv(os.path.join(HERE, 'results', run, 'cases.csv'))
        r = pd.read_csv(os.path.join(HERE, 'results', run, 'replies.csv'))
        ag = c[c.policy == 'agent']
        per_t = ag.groupby('template').action_ok.sum() * 2 > ag.groupby('template').size()
        return m, dict(templates_right=int(per_t.sum()), action_acc=float(ag.action_ok.mean()),
                       reply_acc=float(r.agent_ok.mean()), cost=float(ag.cost_usd.sum() + r.agent_cost_usd.sum()),
                       api_equiv=float(ag.get('api_equiv_usd', pd.Series([0.0])).fillna(0).sum()
                                       + r.get('agent_api_equiv_usd', pd.Series([0.0])).fillna(0).sum()),
                       fallbacks=int(ag.fallbacks.sum()), minutes=round((time.time() - t0) / 60, 1))
    os.makedirs(os.path.join(HERE, 'results'), exist_ok=True)
    par = len(a.models) if SCALE != '1' else safe_workers(len(a.models))
    with cf.ThreadPoolExecutor(par) as ex:                     # the models run side by side when memory allows
        for m, v in ex.map(one, a.models):
            res[m] = v
            log(f"## {time.strftime('%Y-%m-%d %H:%M')} dev, {MODELS[m]}, effort {a.effort}, 1 run\n"
                f"templates right {v['templates_right']}/14, action {v['action_acc']:.0%}, replies "
                f"{v['reply_acc']:.0%}, fallbacks {v['fallbacks']}, cost ${v['cost']:.2f}, "
                f"{v['minutes']} min. Output: results/{DEV_RUN.format(m=m)}/summary.md")
    best = max(v['templates_right'] for v in res.values())
    tier = {k: i for i, k in enumerate(MODELS)}           # haiku < sonnet < opus when no cost is billed
    order = sorted(res, key=lambda m: (res[m]['cost'] + res[m]['api_equiv'], tier.get(m, 9)))
    pick = next(m for m in order if res[m]['templates_right'] >= best - 1)      # cheapest within one template
    fr = dict(model=MODELS[pick], effort=a.effort, frozen_at=time.strftime('%Y-%m-%d %H:%M'), dev=res,
              hashes=hashes(), rule='cheapest model within one dev template of the best (SPEC Section 7)')
    with open(FREEZE, 'w', encoding='utf-8') as f:
        json.dump(fr, f, indent=1)
    log(f"## Freeze {fr['frozen_at']}\nModel {fr['model']} (effort {a.effort}), {fr['rule']}.\n"
        + '\n'.join(f'- sha256 {k} = {v}' for k, v in fr['hashes'].items()))
    return fr


def test(a):
    if not os.path.exists(FREEZE):
        raise SystemExit('no freeze.json: run `python run_eval.py dev` first')
    fr = json.load(open(FREEZE, encoding='utf-8'))
    h = hashes()
    if any(h[f] != fr['hashes'].get(f, h[f]) for f in ('agent.py', 'onecall.py')):
        raise SystemExit('agent.py changed after the freeze: re-run dev and freeze again (a test run must use the '
                         'frozen prompt and tools)')
    posthoc = [k for k in ('incidents.csv', 'replies.csv') if h[k] != fr['hashes'][k]]
    import harness as H
    inc, _ = H.labels()
    tids = [t for t in inc if inc[t]['split'] == 'test']
    if SCALE == '1':
        a.workers = safe_workers(a.workers)
    shards = [tids[i::a.workers] for i in range(a.workers)]
    env = {'RAIL_AGENT_BUDGET_USD': str(a.budget / a.workers)}
    common = ['--scale', SCALE, '--split', 'test', '--agent', fr['model'], '--agent-runs', str(a.runs),
              '--effort', fr['effort'], '--run', TEST_RUN]
    t0 = time.time()
    with cf.ThreadPoolExecutor(a.workers) as ex:
        futs = [ex.submit(harness, common + ['--templates', ','.join(s), '--no-replies'], env,
                          os.path.join(HERE, 'results', f'{TEST_RUN}_shard{i}.log')) for i, s in enumerate(shards)]
        for f in futs:
            f.result()
    # merge: every case is cached by the shards; this pass adds the replies and writes the summary
    harness(common, dict(env, RAIL_AGENT_BUDGET_USD=str(a.budget / a.workers)),
            os.path.join(HERE, 'results', f'{TEST_RUN}_merge.log'))
    out = os.path.join(HERE, 'results', TEST_RUN)
    c = pd.read_csv(os.path.join(out, 'cases.csv'))
    r = pd.read_csv(os.path.join(out, 'replies.csv'))
    k = H.kill_rule(c)
    ag = c[c.policy == 'agent']
    cost = float(ag.cost_usd.sum() + r.get('agent_cost_usd', pd.Series([0.0])).sum())
    log(f"## {time.strftime('%Y-%m-%d %H:%M')} TEST, {fr['model']} (frozen {fr['frozen_at']}), {a.runs} runs per case\n"
        f"Kill rule: wins {k['wins']}, losses {k['losses']}, ties {k['ties']}, one-sided p = {k['p']:.4f}. "
        f"**{k['verdict']}**\nAgent action {ag.action_ok.mean():.0%} vs rules "
        f"{c[c.policy == 'rules'].action_ok.mean():.0%} on {len(ag)} test cases; replies agent "
        f"{r.agent_ok.mean():.0%} vs parser {r.ok.mean():.0%}; run agreement {ag.agree.astype(bool).mean():.0%}; "
        f"fallbacks {int(ag.fallbacks.sum())}; cost ${cost:.2f}; {round((time.time() - t0) / 60)} min.\n"
        + (f"Labels changed after the freeze (post-hoc, rescore and log in labels_log.md): {', '.join(posthoc)}\n" if posthoc else '')
        + f"Output: results/{TEST_RUN}/summary.md")
    import results_report
    results_report.write(out, fr, posthoc, dest=REPORT_DEST)
    return k


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('step', choices=['preflight', 'dev', 'test', 'all'])
    ap.add_argument('--models', default=None, help='default: opus with --pro; haiku,sonnet,opus otherwise')
    ap.add_argument('--effort', default='medium')
    ap.add_argument('--budget', type=float, default=None, help='US$ cap for this step')
    ap.add_argument('--runs', type=int, default=3)
    ap.add_argument('--workers', type=int, default=3)
    ap.add_argument('--rehearse', action='store_true', help='free dry run of the whole pipeline (stand-in, 5%% month)')
    ap.add_argument('--pro', action='store_true', help='use your Claude subscription via `claude -p`, one call per case')
    a = ap.parse_args()
    a.models = [m.strip() for m in (a.models or ('opus' if a.pro else 'haiku,sonnet,opus')).split(',') if m.strip()]
    if a.rehearse:
        rehearse_mode()
    elif a.pro:
        pro_mode()
    if a.step == 'preflight':
        sys.exit(0 if preflight(a) else 1)
    if not a.rehearse and not preflight(a):
        raise SystemExit('preflight failed: fix the items marked FAIL')
    if a.step in ('dev', 'all'):
        a.budget = a.budget or 15.0
        dev(a)
        a.budget = None
    if a.step in ('test', 'all'):
        a.budget = a.budget or 90.0
        test(a)
    if a.step == 'all':
        import demo
        demo.main_from_run(os.path.join(HERE, 'results', TEST_RUN), scale=float(SCALE))


if __name__ == '__main__':
    main()

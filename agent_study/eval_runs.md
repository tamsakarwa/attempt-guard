# Eval runs

Every paid run, in order (SPEC Section 4, step 5). Written by run_eval.py.

## 2026-12-13 09:04 dev, pro:opus, effort medium, 1 run
templates right 8/14, action 55%, replies 83%, fallbacks 0, cost $0.00, 38.8 min. Output: results/paid_dev_opus/summary.md

## Freeze 2026-12-13 09:04
Model pro:opus (effort medium), cheapest model within one dev template of the best (SPEC Section 7).
- sha256 agent.py = 1ff789a5ffb66d3416834d592a527f2928f796158170df367d71776b4fa107e8
- sha256 onecall.py = 665457529f92a00c88629c90da17acd083c6fc3e1dd21c826408c555bc76e028
- sha256 incidents.csv = 8fcc17fa16762041d928f961a1869fe0893b3fc057e60997ca97407288952668
- sha256 replies.csv = f6414ffe3372890c7189402ce552fe1cc0ce73f81027ef9c299f93cc444efb89

## 2026-12-13 09:43 dev, pro:opus, effort medium, 1 run
templates right 11/14, action 76%, replies 89%, fallbacks 0, cost $0.00, 36.1 min. Output: results/paid_dev_opus/summary.md

## Freeze 2026-12-13 09:43
Model pro:opus (effort medium), cheapest model within one dev template of the best (SPEC Section 7).
- sha256 agent.py = d01207d582f649f722ac93019ef1bd2d3c299aea74fd803182877dffbbf674c8
- sha256 onecall.py = fae93097b154afdef879d7f5c94b6b2dbe7f9707412466ef1c7621935f80c42a
- sha256 incidents.csv = 8fcc17fa16762041d928f961a1869fe0893b3fc057e60997ca97407288952668
- sha256 replies.csv = f6414ffe3372890c7189402ce552fe1cc0ce73f81027ef9c299f93cc444efb89

## 2026-12-14 00:21 TEST, pro:opus (frozen 2026-12-13 09:43), 1 runs per case
Kill rule: wins 10, losses 7, ties 29, one-sided p = 0.3145. **FAIL: drop the "AI is the core" claim (SPEC kill rule)**
Agent action 67% vs rules 62% on 138 test cases; replies agent 74% vs parser 45%; run agreement 100%; fallbacks 0; cost $0.00; 338 min.
Output: results/paid_test/summary.md

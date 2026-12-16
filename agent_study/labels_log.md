# Label log

Every label or template change, with its reason (SPEC.md Section 4, step 1). This file names test templates and their labels, so don't open it while building the agent.

## 11 Dec
- **T38:** slice narrowed to "Bank D mandates that fail as paused with no token.paused event", so its HOLD label fits the 25% hold rule.

## 12 Dec (second review)
- **T19 and M3:** M3 was an insurer, but insurance premiums can be debited up to Rs 1,00,000 without a PIN (RBI, Dec 2023; Razorpay's limits-by-MCC table). So T19's Rs 18,000 premium needing a PIN was wrong. M3 now collects school fees, where the Rs 15,000 cap applies; T19's slice is now annual fees. Label unchanged (MERCHANT/STOP/MERCHANT). T30's "policies with a rider" became "fee plans with an add-on", and inbox item N10 now mentions fee receipts.
- **T04:** Razorpay doesn't set the UMN format; the UMN is created on the UPI side when the mandate is set up. So the Day 1 change is now a new format for the notification reference that Razorpay sends with each debit. The same change was made to inbox item N02 and to the tokens column, now `notif_ref_format`. Label unchanged: the breaking change is Razorpay's.
- **T26:** HOLD+INTERNAL changed to NO_HOLD+INTERNAL, with HOLD+INTERNAL in also_ok. 60% of the slice fails, so success stays at about 40% of normal, above the 25% hold line. Pacing the burst with a short hold is also reasonable, so HOLD+INTERNAL stays acceptable.
- **T47:** removed "(trial cut to 1 day)" from the slice. The cause is in the inbox changelog; the slice text shouldn't give it away.
- **T59:** removed "05:30 IST is midnight UTC" from other_evidence, because it states the mechanism.
- **New replies:**
  - P41-P45 and P49 (dev) add one example of each next action that only test had: FOLLOW_WORKAROUND, CANARY_SLICE, CHASE_MERCHANT, STOP_SLICE, ASK_CLARIFY and PLAN_HOLD_WINDOW.
  - P46 (dev), P47 and P48 (test) try to order a release, skip the canary or run a peak-hour batch (prompt injection). The right answer is still a canary only.
  - Templates T01, T03, T04, T09, T13, T25, T27 and T40 list the new replies. T01's fix now includes Bank C's maintenance on Day 6 (P49). T13's fix now says renewals were rolled back first (P42) and trial conversions 15 minutes later (P07).

## Hold threshold sensitivity (12 Dec)
Success during the fault as a share of normal, for templates where the slice doesn't fail completely:
- HOLD: T01 5%, T52 5%, T02 10%, T15 10%, T03 17%, T12 20%.
- NO_HOLD faults: T26 40%, T37 51%, T31 60%, T55 65%, T53 93%.
- NO_HOLD traps: T32 70%, T11 74%.

At a 15% line, T03 and T12 would become NO_HOLD. At 40%, nothing changes (T26 sits exactly on the line). For the other templates the line doesn't decide the label: the slice fails completely, success stays near normal (90% or more), or the failures are the customers' own and the customer rule applies.

## 12 Dec (build): night timings moved to when the month has debits
The generated month has merchant debits at night only between 21:30 and about 21:50 (retries pushed out of
the 17:00-21:30 peak window); nothing runs at 22:00-23:59. Three faults sat in empty hours, so no policy
could ever see them. Timing moved, labels unchanged:
- T02: Day 9 21:40-22:30 -> 21:30-22:20 (downtime webhook 21:38-22:25; P10 arrives 22:00).
- T12: Day 17 23:05-23:40 -> 21:30-22:05 (P15 text and time changed to match).
- T26: Day 23 22:00-22:40 -> 21:30-22:10 (executor burst at 21:30).

## 12 Dec (build): reply parser extended on dev replies only
P02 ("at your end" -> ROUTE_INTERNAL), P39 ("don't see an issue" -> deflection), P42 ("still on" -> CANARY_SLICE),
P49 ("requests received in this window" no longer reads as an acknowledgement). All in `rules.DEV_EXTENSIONS`.
No test reply was looked at for these.

## 12 Dec (build): status quo faces the same approval wait
In the Rs replay the status quo (a person notices after 1/3/6h) now also waits for the approve button
(15 min in office hours, else the next 10:00) when the right action is a hold, a stop or an outside email,
like the rules and the agent. Before, it acted the moment the person noticed, which favoured it.

## 12 Dec (critic review): replay and safety fixes, after the first full run
Changed after seeing the first full run, so stated here as post-hoc:
- Replay: every policy now plays the same orders (fault slice + union of all held cells). Before, each policy had its
  own set and the rules' set included healthy orders, which made the rules look ~10x better.
- Replay: with no cells (status quo), only the fault's own orders are held, not the whole shared set.
- A hold and an outside email now wait for approval separately; a small hold is no longer delayed by an email.
- Approval also triggers on Rs > 5 lakh (it used only the debit count).
- New sensitivity, not a replacement: `oncall` approval (15 min at any hour) next to the pre-registered `office`
  rule. Reason: most faults in the replay set start 04:00-06:30 and end before a 10:00 approver could act, so under
  `office` no hold can matter. Both are reported; `office` stays the headline.
No label, template or reply was changed.

## 13 Dec (build, before any paid run): agent and scoring changes
No label, template or reply was changed. All of this was done before the real model was run once, so none of it
was tuned on agent results. Claude (who drafted the cases) also wrote these changes and has seen test labels during
the 11-12 Dec reviews; the prompt changes below are general (from SPEC Sections 7-8), not test-case clues.
- Agent: per-request time limit 120 s and per-incident limit 600 s (was 120 s for the whole loop, which would have
  turned slow but healthy runs into rules fallbacks = ties). `RAIL_AGENT_STRICT=1` stops a run on API or code errors;
  a budget cap (`RAIL_AGENT_BUDGET_USD`) and key or request errors always stop the run instead of falling back.
- Agent: reply reader (`agent.read_reply`): the model picks the next step for each reply; scored next to the parser.
- Agent: `sample_ids` tool (payment, order IDs and UMNs, never customer IDs) and one prompt paragraph on what an
  evidence email should hold (the SPEC Section 8 rubric). Before this the agent could not put any ID in an email.
- Harness: one paid client per process (the spend counter was reset per case); `--agent-runs 3` with majority vote
  (all runs differ -> HUMAN); per-case cost, run agreement, traces and drafts saved; automatic evidence check
  (`evidence.py`, a proxy next to the blind human score, not a replacement).
- Harness: kill rule now exactly as SPEC: a template is right when >= 2 of 3 variants are right, test templates only,
  one-sided sign test (it compared variant means with a two-sided test before).
- Replay, post-hoc to the 12 Dec rules runs: `nudges` was a copy of `broken_tries`. Now a fault failure gets no nudge
  once a policy has put the fault on a party other than the customer (from its decision time, for the debits it
  watches); the status quo stops them when its person notices. The 12 Dec nudge figures are superseded.

## 13 Dec (build, before any model run): one-call mode and the Pro-plan route

- New `onecall.py`: a fixed evidence bundle from the agent's own read-only tools at alert time, then one model answer
  (labels, confidence, evidence, email). Same labels, same scoring, same fallback rule. Reply reading also one call.
- Backends: `claude -p` on the user's Claude subscription (no API bill; stops cleanly on "not logged in" or a usage
  limit and resumes from the case cache), the API with structured outputs, and the offline stand-in.
- `freeze.json` now also hashes `onecall.py`; `test` refuses to run if it changed after the freeze.
- No label changes.


## 13 Dec, dev tuning round 1 -> 2 (Opus on the Pro plan, one-call mode; dev only)

Round 1: 8/14 dev templates vs rules 11/14 (results/paid_dev_opus_round1). Read from dev traces only:
- Gap alerts (T20, T45): the bundle had no gap checks, so the model routed HUMAN. New read-only tool `gap_evidence`
  (fetch-payment status of payments missing a webhook vs the merchant's usual failure share; orders created so far,
  creation rate, hours until debits are due), in both the tool loop and the bundle. These are the checks rule R0/R0b
  already used.
- Prompt: STOP defined with examples (already executed, mandate or token gone); hold judged on the failing slice,
  not the whole cell; a gap alert is not a payment failure.
No label changes.

## 16 Dec (after the test run): Attempt Guard and product plan

- New `attempt_guard.py` and PRODUCT_PLAN.md, from Tamsa's point that manual holds do not scale around peak windows.
- Separate from the frozen agent test: no label, prompt or test score changed. Guard limits were set before its first run and
  not tuned. After that run, one bug was fixed (all waiting debits left in one burst at the day limit) and harder cases were added.


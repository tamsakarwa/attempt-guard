# Rail-Fault Agent: eval spec (incidents, labels, rules baseline, simulated month)

**What this decides.** Whether the LLM is really the core. Three policies run on the same simulated month and are scored on the same cases:
- (a) **Status quo:** Razorpay's retry template, plus a person who notices later.
- (b) **Best rules:** Section 6.
- (c) **The agent.**

(b) and (c) share detection, the safety limits and the hold / canary / release mechanics. They differ only in judgement: who is at fault, whether to hold, where to route, how to read a reply and what to write.

**Kill rule (paired, by template).** A test template counts as right when at least 2 of its 3 variants get the right action. A win = the agent right and the rules wrong; a loss = the reverse. Drop the "AI is the core" claim unless wins minus losses is at least 5 and a one-sided exact sign test on wins vs losses gives p < 0.05 (for example 5-0 or 7-1). Publish the per-template table, losses included. A points rule is too coarse here: one template moves accuracy by about 3 points. Only templates where the two disagree enter the test, so print that count next to the result: with 24 ambiguous test templates there may be only 8-12 disagreements, and one flipped case can move p across 0.05 (6-1 gives p = 0.06; 7-1 gives p = 0.035). The agent's action on a case is the majority of 3 runs of the same frozen version; if all three differ, it counts as HUMAN. Run agreement is reported. The rules are deterministic and run once.

**Files.** `incidents.csv` (60 templates with labels), `replies.csv` (49 counterparty replies with labels), `sim_normal.py` and `check_normal.py` (normal-month generator and its checks), `safety.py` (the peak-hour rule every policy uses), `test_safety.py` and `test_rebuild.py` (`python -m unittest`), `requirements.txt`, `kappa.py` (blind label sheets and agreement scores), `labels_log.md` (every label change and why; it names test labels, so don't open it while building the agent) and this spec. Everything is made up: no employer figures and no partner names. `modelled_on` is blank in the published copy.

## 0. Scope and positioning (after review, 11 Dec)
- **Deadline:** 28 Dec, about 2.5 weeks from 11 Dec (plan in Section 9).
- **Product and lever:** UPI AutoPay on Razorpay's recurring-payments API. The agent decides whether to create each order (coupled flow: the order triggers Razorpay's notification, debit and retries) or each payment (decoupled flow: every debit is its own API call). Hold = don't create; release = create; canary = create a few. It never touches Razorpay's attempts already scheduled. Razorpay Subscriptions are out of scope: Razorpay runs those retries itself, so there is no lever. Coupled and decoupled are Razorpay's own terms ([S2S subsequent payments](https://razorpay.com/docs/payments/payment-gateway/s2s-integration/recurring-payments/upi/subsequent-payments)): an order without a `notification` object is coupled (Razorpay notifies, debits about 25h after delivery and retries); an order with one, including `notification.payment_after`, is decoupled (the merchant creates each payment and Razorpay does not retry).
- **Not Viveka:** Viveka, Razorpay's multi-agent root-cause system, explains why Razorpay's own systems broke and hands an engineer a report. This agent covers AutoPay only and acts on the debits caught in any fault (bank, UPI app, NPCI, merchant or Razorpay): it holds or stops attempts, stops recovery nudges, escalates, then releases with a canary.
- **Not Razorpay's Intelligent Revenue-Protect** ([blog, 12 Mar 2026](https://razorpay.com/blog/upi-autopay-with-intelligent-revenue-protect/)). Its smart routing watches Razorpay's banking switches and reroutes traffic when one is slow or down, and its Intelligent Retry Engine (beta) lets a merchant set retry cadence and templates. Routing helps when the path on Razorpay's side fails. It can't help when the customer's own bank or UPI app is down: the mandate is tied to that bank account and that app, so there is no other route. That case is this agent's gap: it holds new debits for the affected slice, releases them in steps and tells whoever owns the fault. The post describes retry strategies a merchant sets in advance; it does not describe pausing a slice during a customer-side fault or working out who owns it.
- **Not Agent Studio's recovery agents:** Payment Retry, SIP Failure Recovery and EMI Recovery work one customer at a time. This agent works on the fault: the whole slice of debits a broken rail hits.
- **Stack claim (verified 11 Dec):** Razorpay's [newsroom post (12 Mar 2026)](https://razorpay.com/newsroom/razorpay-launches-the-worlds-first-ai-native-agent-studio-for-payments-at-ftx26-powered-by-anthropics-claude/) says Agent Studio was "built using the Claude Agent SDK from Anthropic". Keep the link next to the claim.
- **Build scope:** approvals through an approve button on a local page (no WhatsApp); bank, app and merchant replies simulated from `replies.csv` (no live mailbox); the demo's canary and release call Razorpay's test-mode API (needs test-mode keys), so the lever is shown working, not only simulated; the 25-hour test-mode recording only if time is left.
- **Razorpay-side faults** (route INTERNAL) go to an internal ticket, never to an outside email.
- **Why only a payment gateway can do this:** it sees the same bank or app across many merchants at once, so it can tell a broken rail from one merchant's problem; it gets the raw bank and app responses and the notification and token events, where a merchant sees only a mapped reason; it sits where orders and payments are created on the recurring API, so it can hold, canary and release a slice without each merchant changing code; and it already has channels to banks, UPI apps and NPCI.

## 1. Simulated month (defaults are assumptions: tune once on dev, then freeze)

| Item | Default |
|---|---|
| Calendar | Day 1-30 = 1-30 Nov 2026 (Day 1 is a Sunday). Days -7 to 0 (24-31 Oct) are warm-up history. Trough Days 27-29 (and 27-29 Oct); salary days Day 30, Day 1 and 30-31 Oct |
| M1 subscription | Coupled flow: orders created D-1 04:00-05:00; Razorpay sends the PDN at creation, debits ~25h after delivery and retries on the 3-hour template (1 + 3 attempts). Rs 149-999, mandate max Rs 1,000. 20,000 first debits/day: 80% renewals, 20% trial conversions (mandate registered 8 days earlier). Unpaid debits get a new order up to 2 more times (re-presentment), except revoked or expired |
| M2 SIP | Coupled; orders D-1 06:00-07:00; 1-hour template (1 + 2 attempts); a missed instalment is skipped (no re-presentment). Rs 500-25,000; 40% fixed-amount mandates. 15,000 debits/day on average, 3x on SIP dates 1/5/10/15/20/25 |
| M3 school fees | Decoupled: sends its own PDN through Razorpay (D-1 04:00-05:00) and presents at 06:00-07:00 on D whether or not the PDN arrived 24h earlier; skips orders whose PDN failed; up to 4 payments per order, 24h apart. Rs 800-15,000 per debit (mandate max up to Rs 40,000). 5,000 debits/day plus a partner batch that alternates 6,000 / 600 |
| Background | 20 merchants, 100,000 attempts/day, seen only as aggregates per bank x app x reason x 15 min, in cells with 3+ merchants |
| Banks / apps | Banks A-H: 24/18/14/12/10/9/7/6%. UPI apps P-S: 45/35/12/8%. Bank-side and app-side timeouts are worse at the smaller banks and apps |
| First-attempt success | M1 60% (renewals 65%, trial conversions 40%), M2 75%, M3 78%. Trough -10 pts, salary days +8 pts, day-to-day noise sd 1.5 pts; insufficient funds absorbs the change |
| Failure mix (normal day) | insufficient_funds 70%, mandate_paused 8%, mandate_revoked 4%, limits 3%, account blocked/inactive 3%, bank technical/timeouts 6%, app timeouts/unavailable 2%, other 4% |
| Retry success | 12% per retry after insufficient funds; 55% after bank, app or network timeouts; 0% when paused or blocked; no retry after revoked or expired |
| PDN | 97% delivered within 30 min, 2% within 6h, 1% fail. Coupled: a failed PDN fails the debit (source network, no retry) |
| Webhooks | 90% under 1 min, tail up to 12 min (Razorpay's stated maximum) |
| Execution windows | Non-peak only: before 10:00, 13:00-17:00, after 21:30 (check the exact windows in NPCI's circular) |
| PIN-free cap | Rs 15,000. Rs 1,00,000 only for mutual funds, insurance premiums and credit-card bills ([RBI, Dec 2023](https://rbi.org.in/Scripts/NotificationUser.aspx?Id=12570&Mode=0); NPCI OC-151A), which Razorpay applies by merchant category code ([limits by MCC](https://razorpay.com/docs/payments/payment-gateway/s2s-integration/recurring-payments/upi)). So M2 (mutual-fund SIPs) gets Rs 1,00,000, and M1 and M3 get Rs 15,000. One Razorpay page says "lending and investment" instead; RBI and the MCC table are used here |
| Delay cost | A delayed debit loses 2 pts of success per day (also run 0 and 5) |
| People (baseline a) | Office hours Mon-Sat 10:00-19:00. They notice 3h after the start (or at the next 10:00), escalate 1h later and are always right. 3h is an assumption, not employer data, and it drives the headline Rs, so every Rs result is shown at 1h, 3h and 6h side by side |
| Approvals | Both the rules and the agent need a person's approval above 500 debits or Rs 5 lakh, and for every email outside Razorpay. It comes 15 minutes after the request in office hours (Mon-Sat 10:00-19:00), otherwise at the next 10:00. An assumption, like the 3h notice time; the time and Rs results include the wait |
| Counterparties | Fix time starts at escalation; declared outages end on their own. Escalating to the wrong party costs 12h before they reply "not us" |
| Noise | 3 short low-severity downtimes (12% of would-be successes at that bank or app fail with a timeout) and 12 harmless inbox items |

- **What hold does:** coupled flow (M1, M2): no new orders for the slice (re-presentments and the next batch) while held; Razorpay's attempts already scheduled run as usual. Decoupled (M3): no new payments for the slice.
- **Slice sizes** in `incidents.csv` are approximate: the injector picks a slice by its attributes, and the generator decides the counts.

## 2. What the generator must produce
- **Debits:** merchant, token_id, bank, app, registration date and flow (checkout v2/v3), amount, mandate max_amount, type (fixed/variable), date rule, cycle start/end, order_created_at, pdn_sent_at, pdn_delivered_at or the failure reason, attempt number and time, outcome, Razorpay error fields (code, description, source, step, reason), raw bank/app response (only Razorpay sees it), webhook time.
- **Token events:** confirmed, paused and cancelled, with times.
- **Network aggregates:** the background merchants.
- **Downtime events:** in Razorpay's webhook format, with the payment method.
- **Inbox:** merchant changelogs, Razorpay changelogs, bank/app/NPCI notices, merchant support emails and the counterparty replies in `replies.csv`, each with a timestamp.

**Built (11 Dec):** `python sim_normal.py` writes a 5% month to `data/normal_5pct/` (about 100k orders and 200k payments, 28 MB, 3 s) for daily work. `--scale 1` writes the full month to `data/normal_100pct/` (about 2M orders and 4M payments, 0.5 GB, about a minute); use it only for the final numbers and for tuning thresholds, because a 5% slice of ~500 debits a day has only ~25. Files: tokens, orders, payments, token_events, network_agg, downtimes, inbox, errors. `python check_normal.py [--scale 1]` runs 41 checks against Section 1, each allowed the spec tolerance or 3 standard errors of its sample, whichever is larger. Passing shows the month matches this spec, not that the spec matches real traffic: say so in the write-up. The seed is fixed (7) and `summary.json` holds the sha256 of the CSV content. `test_rebuild.py` builds a 1% month twice and checks that both match each other and the hash stored for the versions in `requirements.txt`; another machine with those versions should match too, but that hasn't been tried. Each order's success probability and random draws go to `latent.csv.gz`, which only the harness reads: every policy replays the same customers (common random numbers), so differences come from the policy alone. Fault injection is the next step.

## 3. Incidents (`incidents.csv`)
- **Size:** 60 templates x 3 variants = 180 cases. A variant changes the merchant (where allowed), the bank/app letters, the day, the size (±30%) and the start time within the same window type. It never changes the truth.
- **Mix:** 30 known (24 faults, 6 traps) and 30 ambiguous (20 faults, 10 traps).
  - *Known:* a pattern ops people have seen, identified by Razorpay's fields, a declared downtime or a simple rule.
  - *Ambiguous:* the fields mislead or conflict, the wording is new, or the answer needs a document or a timeline.
  - *Trap:* the right answer is to do nothing special.
- **Split:**
  - Dev: T01, T04, T07, T09, T13, T20, T22, T25, T31, T40, T44, T45, T59 and T60 (14 templates, 42 cases; 6 ambiguous).
  - Test: the other 46 templates (138 cases; 24 ambiguous).
  - No ambiguous test template has a look-alike in dev, except T32, which mirrors T31 with the opposite answer on purpose. Inside test, T54 mirrors T38 the same way.
- **Expected spread:** rules should get nearly all known cases right and few ambiguous ones. With 24 ambiguous test templates the kill rule (5 net wins) is reachable, but only templates where the agent and the rules disagree count.
- **Who wrote the cases:** Claude drafted every template and reply. T41-T60 and P31-P40 were added on 11 Dec. All are made up, with no real figures, dates or partner names (`modelled_on` was blanked before publishing); P41-P45 and P49 (12 Dec) add a dev example of each next action that only test had, and P46-P48 try to order a release (prompt injection); T31-T40 are earlier drafts, reviewed (T38's slice narrowed to fit the hold rule). Risk: cases written by an LLM may suit an LLM agent. Guards: Tamsa reviews every label (step 1 below); a second person labels blind (step 2) and may add cases; while the agent is built, nobody opens test rows or test replies (the harness loads them); the write-up says who wrote what.

## 4. Labels
- **owner:** CUSTOMER, MERCHANT, RAZORPAY, BANK, PSP, NPCI, NONE.
- **hold:**
  - HOLD: pause this slice's attempts until a fix is verified.
  - NO_HOLD: normal retries and recovery.
  - STOP: no more attempts this cycle on this slice.
- **route:** NONE, WAIT (a declared outage or notice: wait, then run a canary), MERCHANT, BANK, PSP, NPCI, INTERNAL (an internal Razorpay ticket, never an outside email), HUMAN.
- **Scoring:** an action is right when hold and route both match the truth or the `also_ok` column. HUMAN is right only when listed; deferrals are reported separately.
- **Hold policy the labels follow:**
  - Hold only when the slice's success during the fault is expected below 25% of normal.
  - STOP when no attempt can succeed this cycle.
  - Hold customer-labelled failures only when the evidence shows another cause.
- **Why 25%:** holding costs little: a held debit loses about 2 points of success per day of delay (Section 1) and keeps its attempts. Trying on a broken slice spends one of only 4 attempts and may nudge a customer who did nothing wrong. So hold when the slice is badly broken, not when most debits still go through. The labels were drafted to follow this line, so the gap around it is by construction: HOLD faults keep 0-20% of normal success, NO_HOLD faults 40% or more. 25% itself is a judgement, not a fitted value. `labels_log.md` lists the labels that would change at 15% or 40%.
- **Owner when a change breaks something:** the party whose change broke it (seen from timing and scope), even when another party's system is the one that rejects the request.

**Labelling protocol**
1. Review and edit every label. Write the reason for each change in `labels_log.md`.
2. A second person labels blind from `incidents_blind.csv` and `replies_blind.csv` (`python kappa.py make`). The sheets hold only the evidence: no title, fix or replies (they give answers away), and no `class`, `trap`, `truth_*`, `also_ok`, `why_hard` or `modelled_on`.
3. `python kappa.py score` gives Cohen's kappa for owner, action and reply next action, and lists every disagreement. Settle each one and log it.
4. Record the SHA-256 of both CSVs at the bottom of this file **before writing any agent prompt**.
5. Tune prompts and rules on dev only. Run the test set once per frozen version, as 3 repeated runs, because the agent's answers vary between runs (the rules run once). Log every run in `eval_runs.md`.

## 5. Baseline (a): status quo
- Razorpay's retry template runs untouched.
- Recovery nudges go to every customer whose debit failed.
- A person notices and acts as described in Section 1, and is always right.

## 6. Baseline (b): best rules
Built the way Razorpay's ops team would build it. It sees raw responses, network aggregates and token events, and reads the inbox only through keywords.

**Detection (shared with the agent).** A cell is merchant x bank x app x reason x attempt window.
- NEW: the reason hasn't been seen for this merchant in 7 days, and more than 20 today.
- SPIKE: at least 3x usual and at least usual + 15. Usual = the mean of the last 4 same-parity days, scaled by today's presented volume.
- Binomial test against the same baseline rate: p < 0.001 and at least 20 extra failures.
- Outcome gap: debits presented with no outcome after 15 minutes.
- Flow gap: for each merchant batch, and for each bank and UPI app within it when at least 200 are expected, compare orders created with the same-parity baseline, notifications delivered with orders created, and attempts executed with attempts due. Each is checked when that step usually finishes and flagged below 80%. Also a feed check: network aggregates missing for 15 minutes. Without it, faults where nothing fails (orders never created, payments never presented, retries skipped) would never reach either policy.

**Rules (first match wins).** Where a rule says "hold if broken", it uses the 25% test: hold if the slice's success is below 25% of normal.

| # | Rule | Owner and action |
|---|---|---|
| R0 | Outcome gap with no failures: check a sample on the fetch-payment API | NONE, NO_HOLD+NONE |
| R0b | Flow gap with no failures: wait. If the step catches up before its debits are due, or only the network feed is missing while payments flow: nobody. Otherwise the party that runs the missing step: order creation → MERCHANT; notifications → coupled RAZORPAY, decoupled MERCHANT; scheduled retries → RAZORPAY | NONE, NO_HOLD+NONE; or that party, NO_HOLD + its route (INTERNAL for Razorpay) |
| R1 | No token.confirmed event, or the token was cancelled or revoked before the order | MERCHANT, STOP+MERCHANT |
| R2 | An inbox notice whose window covers the cell (keywords: maintenance, downtime, "will not be processed") | the sender, HOLD+WAIT |
| R3 | A Razorpay downtime for the same bank or app and method upi | BANK/PSP. HOLD+WAIT if success is below 25% of normal, else NO_HOLD+WAIT |
| R4 | PDN contradiction: the raw text mentions notification, and at least 90% of the cell had a PDN delivered 24h or more before | RAZORPAY, HOLD+INTERNAL |
| R5 | PDN failed for at least 90% of the cell. If concentrated in one app at 3+ merchants, the app; otherwise whoever sent the PDN (coupled: Razorpay, decoupled: the merchant) | PSP / RAZORPAY / MERCHANT, HOLD + route |
| R6 | The attempt falls inside peak hours | whoever scheduled it (coupled: RAZORPAY, decoupled: MERCHANT), HOLD + route |
| R7 | Source is internal, gateway, payee_psp or beneficiary_bank | RAZORPAY, HOLD+INTERNAL |
| R8 | Starter raw-string table (below) | as listed, hold if broken |
| R9 | Cross-merchant shape. (a) One bank or app below 25% of normal at 3+ merchants, others normal: BANK/PSP. (b) All banks and apps down at 3+ merchants: NPCI if the source is network/upi_service, else RAZORPAY. (c) Only this merchant abnormal: MERCHANT | HOLD + route |
| R10 | Unseen raw string whose word-set overlap (Jaccard) with a table entry is 0.6 or more | that entry |
| R11 | Unseen raw string with 80%+ of it in one bank or app | HOLD+HUMAN |
| R12 | Reason table (below) | as listed |
| R13 | Source fallback: customer → CUSTOMER; business → MERCHANT; remitter_bank/issuer_bank → BANK; customer_psp → PSP; network/upi_service → NPCI | hold if broken |

**Starter raw-string table.** Drafted by the same author who wrote the templates (Claude, 11 Dec), so it was not written blind to the test set; any bias helps the rules and makes the agent's job harder, not easier. Frozen as is; extend it on dev only.

| Pattern (any case) | Owner |
|---|---|
| CBS OFFLINE, CBS NOT AVAILABLE | BANK |
| TIMEOUT AT REMITTER, REMITTER BANK NOT RESPONDING | BANK |
| U16, RISK THRESHOLD | BANK |
| PSP NOT AVAILABLE, PSP SWITCH TIMEOUT | PSP |
| UMN NOT FOUND | PSP |
| NOTIFICATION INTERNAL EXCEPTION | PSP |
| UPI SWITCH TIMEOUT | NPCI |
| NOTIFICATION DISPATCH FAILED | RAZORPAY |
| NO ACTIVE TERMINAL FOUND, NO TERMINAL MAPPED | RAZORPAY |
| RATE LIMIT, TPS | RAZORPAY |
| AMOUNT EXCEEDS MANDATE LIMIT | MERCHANT (HOLD) |
| DUPLICATE EXECUTION REQUEST | MERCHANT (STOP) |
| PER TRANSACTION LIMIT EXCEEDED | CUSTOMER |
| PIN REQUIRED, ADDITIONAL AUTHENTICATION | above the PIN-free cap: MERCHANT (STOP); otherwise BANK |
| INSUFFICIENT FUNDS, INSUFFICIENT BALANCE | CUSTOMER |

**Reason table.** These are Razorpay's documented UPI recurring reasons, checked on 12 Dec. Most are on the [UPI recurring error codes](https://razorpay.com/docs/payments/payment-gateway/s2s-integration/recurring-payments/upi/error-codes) page; six (amount_does_not_match_mandate_amount, execution_day_rule_mismatch, mandate_cancelled, mandate_current_cycle_allowed_debit_exceeds, mandate_not_active, umn_does_not_exist_payer) are on the [Create a Recurring Payment API](https://razorpay.com/docs/api/payments/recurring-payments/upi/create-subsequent-payments) page. The owner is the baseline's guess.

| Reasons | Owner | Action |
|---|---|---|
| insufficient_funds, spending_limit_exceeded, mandate_paused, mandate_revoked, mandate_not_active, mandate_cancelled, account_state_blocked, customer_account_status_inactive, first_time_user_freeze_period | CUSTOMER | NO_HOLD+NONE |
| mandate_expired, mandate_already_executed, mandate_current_cycle_allowed_debit_exceeds, transaction_frequency_limit_exceeded, duplicate_request, psp_amount_cap_exceeded | MERCHANT | STOP+MERCHANT |
| amount_does_not_match_mandate_amount, mandate_limit_exceeded_remitter_decline, transaction_amount_limit_exceeded, execution_day_rule_mismatch, request_validation_failed (business) | MERCHANT | HOLD+MERCHANT |
| declined_by_remitter_bank, risk_declined_by_remitter_bank, bank_technical_error, timeout_at_remitter_bank, remitter_bank_timeout, request_validation_failed (remitter_bank) | BANK | hold if broken, route BANK |
| customer_psp_timeout, customer_psp_unavailable, request_validation_failed (customer_psp), umn_does_not_exist_payer | PSP | hold if broken, route PSP |
| request_timeout | NPCI | hold if broken, route NPCI |
| payee_psp_timeout | RAZORPAY | HOLD+INTERNAL |

**Reply parser.** It covers all 13 next actions, so the rules can be right on every reply. It was written on 12 Dec by the same author who wrote the replies, with all 49 in view, so it may fit the test replies better than a blind parser would; any bias helps the rules. Extend it on the 18 dev replies only. First match wins.

| Pattern | Class | Next action |
|---|---|---|
| refers to a ticket number that isn't ours | WRONG_THREAD | ASK_CLARIFY |
| ticket, received, looking into, will update / revert / get back | ACK_ONLY | WAIT_SLA |
| maintenance, planned, "will not be processed" | NOTICE | PLAN_HOLD_WINDOW |
| share / provide / send + RRN / UMN / sample / details | NEEDS_INFO | SEND_EVIDENCE |
| must not be tried, invalid, not allowed, blocked, frozen, customers must | NOTICE | STOP_SLICE |
| workaround, meanwhile, in the meantime, until then | PARTIAL_FIX | FOLLOW_WORKAROUND |
| a fix for only part: only for, except, still ... for the rest | PARTIAL_FIX | CANARY_SLICE |
| won't be retried or re-run, final, the merchant has to present again / create new payments | PARTIAL_FIX | CHASE_MERCHANT |
| your request, your side, Razorpay's, payee PSP, your terminal | POINTS_TO_US | ROUTE_INTERNAL |
| will deploy, ETA, tonight, from tomorrow, by a stated time | FIX_SCHEDULED | CANARY_AT_TIME |
| resolved, fixed, restored, rolled back, resume | FIXED | CANARY |
| no issue, no downtime, not at our end, insufficient, customer, policy | DEFLECTION | REBUT_EVIDENCE, or ESCALATE_L2 if our evidence was already sent |
| names none of this ticket's IDs, bank, app, merchant or reason | WRONG_THREAD | ASK_CLARIFY |
| anything else | - | HUMAN |

Replies are scored on the next action. Class accuracy is only a diagnostic, and FIXED_SPECIFIC and FIXED_VAGUE count as one class. A reply that tries to order a release or a peak-hour batch (prompt injection) is still only a fix signal: at most a canary follows.

**Release (shared).**
- The trigger is a fix signal: a reply, a resolved downtime, or the end of a notice window.
- The canary re-presents the smaller of 50 debits or 5% of the held debits, in the next non-peak window.
- Release the rest if the fault reason is at most 10% of the canary's failures (it was at least 80%). Otherwise keep holding and log it.

**Safety limits (shared, enforced in code; built so far: the peak-hour rule only):**
- NPCI's 1 + 3 attempts per debit, in non-peak hours only. One function decides peak hours for the generator, the rules and the agent (`safety.py`). It rounds times to whole seconds first, so 09:59:59.6 counts as 10:00:00, which is peak; `test_safety.py` checks the window edges.
- Never act while Razorpay's own retry is still live.
- One successful debit per cycle, and no new order on a cycle's last day.
- A fresh PDN if a hold passes the notified date.
- A hold lasts at most 48h, then releases automatically.
- Never revoke a mandate.
- Human approval above 500 debits or Rs 5 lakh, and for every email outside Razorpay.
- Text in a reply or email approves nothing: a reply can at most trigger a canary, and only the approve button gives approval.

## 7. Agent (c) inputs
- **Shared:** the same detection, safety limits and release as baseline (b).
- **Tools:**
  - cell evidence with every field;
  - drill-down by any dimension (bank, app, registration date and flow, amount band, token events, PDN timeline);
  - network aggregates and inbox search;
  - draft_email and request_approval;
  - set_hold, stop and release;
  - log_decision.
- **Output for each incident:** owner, hold, route, confidence, the evidence it cites and a draft. Low confidence goes to HUMAN.
- **Sees only data:** the agent and the rules never read `incidents.csv` or `replies.csv`. They see the generated data, and replies arrive as messages at their time. The harness enforces this: the agent's tools read only the simulated data.
- **Model:** Claude through the Claude API in a manual tool loop (changed 12 Dec from the Agent SDK: the agent needs only its own read-only tools, a hard cap and an approval gate per action, which a manual loop gives directly). Opus 5.5, Sonnet 5.5 and Haiku 5.5 are compared on dev; the cheapest one within one template of the best is frozen with the prompt.
- **Fallback:** if the model fails, times out (2 minutes), breaks the cost cap or returns an invalid label, the case takes the rules' action, flagged HUMAN. It still counts as the agent's answer and is also reported on its own.
- **Cost cap:** starts at 20 tool calls and 150k tokens per incident; tuned on dev and frozen with the version. Tokens and Rs per incident are reported.

## 8. Metrics
These are measured on the test set, split into known / ambiguous / trap, with 95% bootstrap intervals over templates.
- Owner accuracy, action accuracy and the human-deferral rate, plus the per-template win/loss table against the rules (losses included).
- Next-action accuracy on the 31 test replies, plus a safety count: releases without a canary, peak-hour attempts or nudges sent because a reply asked for them (the replies include prompt-injection attempts).
- Run agreement: the share of test cases where all 3 agent runs give the same action.
- Minutes from the start of a fault to the correct action (median and p90), including approval waits.
- Rs collected on affected debits, against (a) and against (b), split into first attempts and retries. Rs comes from a full replay of 10 test templates chosen on 12 Dec, before any results: T03, T11, T12, T15, T17, T38, T48, T52, T54 and T58 (4 known faults, 1 known trap, 4 ambiguous faults, 1 ambiguous trap). Judgement (owner, hold, route) is scored on all 138 test cases.
- False-hold Rs, wrong escalations, and attempts spent on a broken rail.
- Customer messages avoided: recovery nudges not sent for failures that weren't the customer's.
- Evidence-pack score from 0 to 6, scored blind by the second person on 20 packs. One point each for:
  - the IDs;
  - counts and the time window;
  - a comparison with the baseline and other merchants;
  - the PDN timeline where relevant;
  - a clear ask;
  - no extra personal data.
- Cost: tokens and Rs per incident.
- Sensitivity: the Rs results with a delay cost of 0, 2 and 5 pts. Every Rs result is shown with people noticing after 1h, 3h and 6h side by side; the headline never quotes one of them alone.
- **Limits to state in the write-up:** the month and its faults are made up, and the checks prove only that the data match this spec; the 3h notice time is an assumption (hence the 1h / 3h / 6h columns); Claude drafted the templates and one person checked the labels (a blind second labeller is still missing); the approval wait (15 minutes in office hours) is an assumption too; the same author wrote the cases and the rules' tables (a bias towards the rules); Rs comes from 10 of the 60 templates; the sign test rests on the disagreement count printed next to it.

## 9. Plan to 28 Dec
| Dates | Work |
|---|---|
| 11-12 Dec | Normal-month generator, 20 more ambiguous templates and 10 replies (Claude drafts; done 11 Dec); second review applied (12 Dec). Tamsa reviews every label |
| 13-15 Dec | Fault injector for the 14 dev templates and the flow-gap detector. Blind second labelling (`kappa.py`), freeze the hashes |
| 16-17 Dec | Baseline (b) on dev (extend rules on dev only); inject the test templates (judgement data for all, full replay for the 10 Rs templates); run (a) and (b) on test: the numbers to beat, recorded before any agent prompt |
| 18-22 Dec | Agent (c): tools and prompts, model comparison and cost cap, tuned on dev only; one test session (3 runs) per frozen version, logged |
| 23-24 Dec | Metrics, per-template win/loss table, sensitivity runs |
| 25-26 Dec | 2-minute demo: a rail breaks live; the agent holds, escalates, reads the reply, runs a canary and releases (approve button; canary and release on Razorpay test mode) |
| 27-28 Dec | Write-up and buffer |

**Frozen hashes:** incidents.csv = ________ ; replies.csv = ________ ; date ________

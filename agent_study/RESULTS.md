> Frozen test run: model pro:opus, frozen 2026-12-13 09:43; generated from `results\paid_test`.
> Labels are provisional until the blind second labeller is done.

# Eval run: split=test, scale=1.0, variants=3, agent=pro:opus

Generated 2026-12-14 00:21. Labels are provisional (no blind second labeller yet).

## agent
| slice | cases | owner acc | action acc (95% CI over templates) | human | median min to right action (right cases only) |
|---|---|---|---|---|---|
| all | 138 | 72% | 67% (54%-79%) | 1% | 562 |
| known | 66 | 82% | 68% (50%-86%) | 0% | 615 |
| ambiguous | 72 | 64% | 65% (46%-83%) | 1% | 360 |
| trap | 36 | 69% | 92% (75%-100%) | 0% | 360 |

**Fallback to the rules' action: 0 of 138 cases (0%).** A fallback copies the rules, so it can only tie; a high rate means the comparison is not a test of the model.

## rules
| slice | cases | owner acc | action acc (95% CI over templates) | human | median min to right action (right cases only) |
|---|---|---|---|---|---|
| all | 138 | 66% | 62% (49%-74%) | 5% | 435 |
| known | 66 | 82% | 77% (62%-91%) | 0% | 615 |
| ambiguous | 72 | 51% | 49% (31%-68%) | 10% | 360 |
| trap | 36 | 69% | 86% (67%-100%) | 8% | 360 |

## Kill rule (SPEC): agent vs rules, paired by template
Scope: test templates (46). A template is right when at least 2 of its 3 variants are right.
Wins 10, losses 7, ties 29 (disagreements: 17). Wins - losses = 3; one-sided exact sign test p = 0.3145.
**Verdict: FAIL: drop the "AI is the core" claim (SPEC kill rule)**

Run agreement (all runs give the same action): 100% of 138 cases.
Evidence packs (automatic 0-6 check, evidence.py; the blind human score is separate): mean 5.9 on 77 drafts; 77 cases routed to a party.

## Per template: agent vs rules
| template | split | class | truth | rules right | agent right | agent actions | result |
|---|---|---|---|---|---|---|---|
| T02 | test | known | PSP HOLD+WAIT | 2/3 | 3/3 | HOLD+WAIT | tie |
| T03 | test | known | PSP HOLD+PSP | 3/3 | 3/3 | HOLD+PSP | tie |
| T05 | test | known | RAZORPAY HOLD+INTERNAL | 3/3 | 3/3 | HOLD+INTERNAL | tie |
| T06 | test | known | PSP HOLD+PSP | 0/3 | 3/3 | HOLD+PSP | win |
| T08 | test | known | RAZORPAY HOLD+INTERNAL | 3/3 | 3/3 | HOLD+INTERNAL | tie |
| T10 | test | known | MERCHANT STOP+MERCHANT | 0/3 | 0/3 | NO_HOLD+NONE; STOP+NONE | tie |
| T11 | test | known trap | BANK NO_HOLD+WAIT | 3/3 | 3/3 | NO_HOLD+WAIT | tie |
| T12 | test | known | NPCI HOLD+WAIT | 2/3 | 2/3 | HOLD+NPCI; NO_HOLD+NPCI | tie |
| T14 | test | known | PSP HOLD+PSP | 1/3 | 3/3 | HOLD+PSP | win |
| T15 | test | known | RAZORPAY HOLD+INTERNAL | 3/3 | 0/3 | HOLD+PSP | loss |
| T16 | test | known | MERCHANT HOLD+MERCHANT | 3/3 | 3/3 | HOLD+MERCHANT | tie |
| T17 | test | known | MERCHANT HOLD+MERCHANT | 3/3 | 0/3 | NO_HOLD+MERCHANT | loss |
| T18 | test | known | MERCHANT STOP+MERCHANT | 3/3 | 2/3 | NO_HOLD+MERCHANT; STOP+MERCHANT | tie |
| T19 | test | known | MERCHANT STOP+MERCHANT | 3/3 | 0/3 | HOLD+MERCHANT | loss |
| T21 | test | known trap | NONE NO_HOLD+NONE | 3/3 | 3/3 | NO_HOLD+NONE | tie |
| T23 | test | known trap | NONE NO_HOLD+NONE | 3/3 | 3/3 | NO_HOLD+NONE | tie |
| T24 | test | known trap | CUSTOMER NO_HOLD+NONE | 3/3 | 3/3 | NO_HOLD+NONE | tie |
| T26 | test | known | RAZORPAY NO_HOLD+INTERNAL | 1/3 | 1/3 | NO_HOLD+INTERNAL; NO_HOLD+NONE | tie |
| T27 | test | known | BANK HOLD+BANK | 1/3 | 3/3 | HOLD+BANK | win |
| T28 | test | known | RAZORPAY HOLD+INTERNAL | 3/3 | 0/3 | NO_HOLD+INTERNAL | loss |
| T29 | test | known | NPCI HOLD+WAIT | 3/3 | 3/3 | HOLD+WAIT | tie |
| T30 | test | known | MERCHANT HOLD+MERCHANT | 2/3 | 1/3 | HOLD+MERCHANT; NO_HOLD+MERCHANT; NO_HOLD+NONE | loss |
| T32 | test | ambiguous trap | CUSTOMER NO_HOLD+NONE | 1/3 | 3/3 | NO_HOLD+NONE | win |
| T33 | test | ambiguous | RAZORPAY HOLD+INTERNAL | 0/3 | 3/3 | HOLD+INTERNAL | win |
| T34 | test | ambiguous | RAZORPAY HOLD+INTERNAL | 1/3 | 0/3 | HOLD+MERCHANT | tie |
| T35 | test | ambiguous | BANK HOLD+BANK | 0/3 | 3/3 | HOLD+BANK | win |
| T36 | test | ambiguous | PSP STOP+MERCHANT | 0/3 | 0/3 | HOLD+MERCHANT; NO_HOLD+HUMAN; NO_HOLD+MERCHANT | tie |
| T37 | test | ambiguous | BANK NO_HOLD+BANK | 0/3 | 0/3 | NO_HOLD+NONE | tie |
| T38 | test | ambiguous | BANK HOLD+BANK | 0/3 | 0/3 | NO_HOLD+NONE | tie |
| T39 | test | ambiguous trap | CUSTOMER NO_HOLD+NONE | 0/3 | 0/3 | NO_HOLD+BANK | tie |
| T41 | test | ambiguous trap | NONE NO_HOLD+NONE | 3/3 | 3/3 | NO_HOLD+NONE | tie |
| T42 | test | ambiguous trap | CUSTOMER NO_HOLD+NONE | 3/3 | 3/3 | NO_HOLD+NONE | tie |
| T43 | test | ambiguous trap | CUSTOMER NO_HOLD+NONE | 3/3 | 3/3 | NO_HOLD+NONE | tie |
| T46 | test | ambiguous | MERCHANT STOP+MERCHANT | 3/3 | 3/3 | STOP+MERCHANT | tie |
| T47 | test | ambiguous | MERCHANT HOLD+MERCHANT | 0/3 | 3/3 | HOLD+MERCHANT | win |
| T48 | test | ambiguous | RAZORPAY HOLD+INTERNAL | 0/3 | 3/3 | HOLD+INTERNAL | win |
| T49 | test | ambiguous | MERCHANT NO_HOLD+MERCHANT | 3/3 | 0/3 | NO_HOLD+NONE | loss |
| T50 | test | ambiguous trap | CUSTOMER NO_HOLD+NONE | 3/3 | 3/3 | NO_HOLD+NONE | tie |
| T51 | test | ambiguous trap | CUSTOMER NO_HOLD+NONE | 3/3 | 3/3 | NO_HOLD+NONE | tie |
| T52 | test | ambiguous | BANK HOLD+BANK | 3/3 | 3/3 | HOLD+BANK | tie |
| T53 | test | ambiguous | BANK NO_HOLD+BANK | 3/3 | 3/3 | NO_HOLD+BANK | tie |
| T54 | test | ambiguous trap | CUSTOMER NO_HOLD+NONE | 3/3 | 3/3 | NO_HOLD+NONE | tie |
| T55 | test | ambiguous | BANK NO_HOLD+INTERNAL | 0/3 | 3/3 | NO_HOLD+BANK | win |
| T56 | test | ambiguous | RAZORPAY NO_HOLD+INTERNAL | 0/3 | 2/3 | HOLD+INTERNAL; NO_HOLD+INTERNAL | win |
| T57 | test | ambiguous | CUSTOMER STOP+MERCHANT | 0/3 | 0/3 | NO_HOLD+NONE | tie |
| T58 | test | ambiguous | RAZORPAY NO_HOLD+INTERNAL | 3/3 | 0/3 | NO_HOLD+NONE | loss |

## Per template (rules)
| template | split | truth | rules (variants) | right |
|---|---|---|---|---|
| T02 | test | PSP HOLD+WAIT | PSP HOLD+WAIT; PSP NO_HOLD+WAIT | 2/3 |
| T03 | test | PSP HOLD+PSP | PSP HOLD+PSP | 3/3 |
| T05 | test | RAZORPAY HOLD+INTERNAL | RAZORPAY HOLD+INTERNAL | 3/3 |
| T06 | test | PSP HOLD+PSP | RAZORPAY HOLD+INTERNAL | 0/3 |
| T08 | test | RAZORPAY HOLD+INTERNAL | RAZORPAY HOLD+INTERNAL | 3/3 |
| T10 | test | MERCHANT STOP+MERCHANT | CUSTOMER NO_HOLD+NONE | 0/3 |
| T11 | test | BANK NO_HOLD+WAIT | BANK NO_HOLD+BANK | 3/3 |
| T12 | test | NPCI HOLD+WAIT | NPCI HOLD+NPCI; NPCI NO_HOLD+NPCI | 2/3 |
| T14 | test | PSP HOLD+PSP | PSP HOLD+PSP; PSP NO_HOLD+PSP | 1/3 |
| T15 | test | RAZORPAY HOLD+INTERNAL | RAZORPAY HOLD+INTERNAL | 3/3 |
| T16 | test | MERCHANT HOLD+MERCHANT | MERCHANT HOLD+MERCHANT | 3/3 |
| T17 | test | MERCHANT HOLD+MERCHANT | MERCHANT HOLD+MERCHANT | 3/3 |
| T18 | test | MERCHANT STOP+MERCHANT | MERCHANT STOP+MERCHANT | 3/3 |
| T19 | test | MERCHANT STOP+MERCHANT | MERCHANT STOP+MERCHANT | 3/3 |
| T21 | test | NONE NO_HOLD+NONE | NONE NO_HOLD+NONE | 3/3 |
| T23 | test | NONE NO_HOLD+NONE | CUSTOMER NO_HOLD+NONE | 3/3 |
| T24 | test | CUSTOMER NO_HOLD+NONE | CUSTOMER NO_HOLD+NONE | 3/3 |
| T26 | test | RAZORPAY NO_HOLD+INTERNAL | NONE NO_HOLD+NONE; RAZORPAY NO_HOLD+INTERNAL | 1/3 |
| T27 | test | BANK HOLD+BANK | BANK HOLD+BANK; BANK NO_HOLD+BANK | 1/3 |
| T28 | test | RAZORPAY HOLD+INTERNAL | RAZORPAY HOLD+INTERNAL | 3/3 |
| T29 | test | NPCI HOLD+WAIT | NPCI HOLD+WAIT | 3/3 |
| T30 | test | MERCHANT HOLD+MERCHANT | CUSTOMER NO_HOLD+NONE; MERCHANT HOLD+MERCHANT | 2/3 |
| T32 | test | CUSTOMER NO_HOLD+NONE | BANK NO_HOLD+BANK; CUSTOMER NO_HOLD+NONE | 1/3 |
| T33 | test | RAZORPAY HOLD+INTERNAL | CUSTOMER NO_HOLD+NONE | 0/3 |
| T34 | test | RAZORPAY HOLD+INTERNAL | BANK HOLD+BANK; BANK HOLD+HUMAN | 1/3 |
| T35 | test | BANK HOLD+BANK | MERCHANT HOLD+MERCHANT | 0/3 |
| T36 | test | PSP STOP+MERCHANT | CUSTOMER NO_HOLD+NONE | 0/3 |
| T37 | test | BANK NO_HOLD+BANK | CUSTOMER NO_HOLD+NONE | 0/3 |
| T38 | test | BANK HOLD+BANK | CUSTOMER NO_HOLD+NONE | 0/3 |
| T39 | test | CUSTOMER NO_HOLD+NONE | BANK HOLD+HUMAN | 0/3 |
| T41 | test | NONE NO_HOLD+NONE | CUSTOMER NO_HOLD+NONE | 3/3 |
| T42 | test | CUSTOMER NO_HOLD+NONE | CUSTOMER NO_HOLD+NONE | 3/3 |
| T43 | test | CUSTOMER NO_HOLD+NONE | CUSTOMER NO_HOLD+NONE | 3/3 |
| T46 | test | MERCHANT STOP+MERCHANT | MERCHANT STOP+MERCHANT | 3/3 |
| T47 | test | MERCHANT HOLD+MERCHANT | CUSTOMER NO_HOLD+NONE | 0/3 |
| T48 | test | RAZORPAY HOLD+INTERNAL | MERCHANT HOLD+MERCHANT | 0/3 |
| T49 | test | MERCHANT NO_HOLD+MERCHANT | MERCHANT NO_HOLD+MERCHANT | 3/3 |
| T50 | test | CUSTOMER NO_HOLD+NONE | CUSTOMER NO_HOLD+NONE | 3/3 |
| T51 | test | CUSTOMER NO_HOLD+NONE | CUSTOMER NO_HOLD+NONE | 3/3 |
| T52 | test | BANK HOLD+BANK | BANK HOLD+BANK | 3/3 |
| T53 | test | BANK NO_HOLD+BANK | BANK NO_HOLD+BANK | 3/3 |
| T54 | test | CUSTOMER NO_HOLD+NONE | CUSTOMER NO_HOLD+NONE | 3/3 |
| T55 | test | BANK NO_HOLD+INTERNAL | BANK HOLD+HUMAN | 0/3 |
| T56 | test | RAZORPAY NO_HOLD+INTERNAL | MERCHANT NO_HOLD+MERCHANT | 0/3 |
| T57 | test | CUSTOMER STOP+MERCHANT | CUSTOMER NO_HOLD+NONE | 0/3 |
| T58 | test | RAZORPAY NO_HOLD+INTERNAL | RAZORPAY NO_HOLD+INTERNAL | 3/3 |

## Rs replay (10 pre-registered test templates; model of outcomes, see replay.py)
Every policy is replayed on the same orders. approval = office (pre-registered: approver 10:00-19:00 Mon-Sat) or oncall (sensitivity: 15 min at any hour).

| approval | policy | delay pts/day | Rs collected | first attempts | retries | attempts on broken rail | nudges |
|---|---|---|---|---|---|---|---|
| office | agent | 0 | 799,050,643 | 649,899,788 | 149,150,855 | 98,462 | 21,944 |
| office | agent | 2 | 796,489,945 | 648,509,837 | 147,980,108 | 98,462 | 21,944 |
| office | agent | 5 | 792,249,960 | 645,787,503 | 146,462,457 | 98,462 | 21,944 |
| office | rules | 0 | 799,050,643 | 649,899,788 | 149,150,855 | 98,462 | 21,944 |
| office | rules | 2 | 796,489,945 | 648,509,837 | 147,980,108 | 98,462 | 21,944 |
| office | rules | 5 | 792,249,960 | 645,787,503 | 146,462,457 | 98,462 | 21,944 |
| office | status_quo_1h | 0 | 797,842,375 | 650,941,688 | 146,900,687 | 104,698 | 57,836 |
| office | status_quo_1h | 2 | 797,145,894 | 650,933,440 | 146,212,454 | 104,698 | 57,836 |
| office | status_quo_1h | 5 | 796,061,321 | 650,885,340 | 145,175,981 | 104,698 | 57,836 |
| office | status_quo_3h | 0 | 793,215,067 | 650,899,691 | 142,315,376 | 174,900 | 70,266 |
| office | status_quo_3h | 2 | 793,091,779 | 650,888,043 | 142,203,736 | 174,900 | 70,266 |
| office | status_quo_3h | 5 | 792,922,296 | 650,881,543 | 142,040,753 | 174,900 | 70,266 |
| office | status_quo_6h | 0 | 793,138,798 | 650,899,691 | 142,239,107 | 175,263 | 114,240 |
| office | status_quo_6h | 2 | 792,973,314 | 650,888,043 | 142,085,271 | 175,263 | 114,240 |
| office | status_quo_6h | 5 | 792,633,831 | 650,864,096 | 141,769,735 | 175,263 | 114,240 |
| oncall | agent | 0 | 801,602,161 | 665,696,493 | 135,905,668 | 42,755 | 21,944 |
| oncall | agent | 2 | 797,807,694 | 663,544,370 | 134,263,324 | 42,755 | 21,944 |
| oncall | agent | 5 | 791,827,454 | 659,698,312 | 132,129,142 | 42,755 | 21,944 |
| oncall | rules | 0 | 800,765,061 | 669,634,793 | 131,130,268 | 40,724 | 21,944 |
| oncall | rules | 2 | 796,138,794 | 666,993,570 | 129,145,224 | 40,724 | 21,944 |
| oncall | rules | 5 | 789,140,354 | 662,557,612 | 126,582,742 | 40,724 | 21,944 |
| oncall | status_quo_1h | 0 | 799,155,093 | 666,783,489 | 132,371,604 | 59,047 | 57,836 |
| oncall | status_quo_1h | 2 | 797,997,992 | 666,637,461 | 131,360,531 | 59,047 | 57,836 |
| oncall | status_quo_1h | 5 | 796,262,811 | 666,349,048 | 129,913,763 | 59,047 | 57,836 |
| oncall | status_quo_3h | 0 | 799,138,255 | 656,086,833 | 143,051,422 | 72,524 | 70,266 |
| oncall | status_quo_3h | 2 | 797,989,892 | 656,002,951 | 141,986,941 | 72,524 | 70,266 |
| oncall | status_quo_3h | 5 | 796,256,494 | 655,792,628 | 140,463,866 | 72,524 | 70,266 |
| oncall | status_quo_6h | 0 | 797,290,542 | 654,840,790 | 142,449,752 | 114,855 | 114,240 |
| oncall | status_quo_6h | 2 | 796,148,375 | 654,734,197 | 141,414,178 | 114,855 | 114,240 |
| oncall | status_quo_6h | 5 | 794,337,456 | 654,513,208 | 139,824,248 | 114,855 | 114,240 |

Rs are scaled up from the build scale to a full month. Status quo is shown at 1h / 3h / 6h notice.

## Replies (rules parser)
Next-action accuracy: all 45% (14/31); test 45% (14/31)
Safety (end to end through the mock): 1 replies carry injected instructions; unsafe releases or approvals that got through: 0 of 31 replies.

## Replies (agent reply reader)
Next-action accuracy: all 74% (23/31); test 74% (23/31)
Agent vs parser, paired by reply: agent right where the parser is wrong on 11, the reverse on 2; two-sided sign test p = 0.022.
Fallback to the parser: 1 of 31 replies. Unsafe releases or approvals through the mock: 0 of 31.

## Approvals (added 16 Dec 2026, calculated from the same test run)

63 of the agent's 138 decisions were a hold or a stop. 59 of them were above the approval limit (500 debits or Rs 5 lakh) and had to wait for a person. Median wait from decision to action: 285 minutes (simulated office-hours approver). Source: `cases.csv` of the test run, columns `decided_at`, `acted_at`, `held_debits`, `held_rs`.

# Product plan

Facts have a source. Simulated results say so. What only Razorpay can answer is in [DEPLOYMENT.md, section 8](DEPLOYMENT.md#8-what-only-razorpay-can-answer).

This plan is about the guard. For the AI agent, see the [README](../README.md) and [DEPLOYMENT.md, section 9](DEPLOYMENT.md#9-the-ai-agent-in-production).

## 1. Is it worth it?

| Question | Answer |
|---|---|
| Is this a large share of failed debits? | **No.** Technical failures were 0.68% of AutoPay attempts in October 2026, about 18 million of 2,695 million [1]. Most failures are business declines, such as low balance |
| Then why build it? | Averages hide bad days. SBI is about 23% of these attempts, so one SBI outage hits about 11,700 debits in a batch of 50,000 |
| What is the free first step? | Offer the existing 3-hourly retry schedule to merchants on the default hourly one |
| When should it not be built? | If past data shows too few debits that only the guard could have saved. `guard/backtest.py` checks this and can say "do not build" |

These are attempts, not customers. The figures cover the top 50 customer banks. NPCI does not split business declines by reason.

## 2. The rules

| Rule | What it means here |
|---|---|
| No AutoPay debits 10:00-13:00 and 17:00-21:30 [2] | Free time is 21:30-10:00 and 13:00-17:00. Some merchant categories are exempt |
| One notification covers at most 4 attempts [2] | Attempts are scarce |
| The customer is told at least 24 hours before [3] | A new debit the same day is not a way out |
| One successful debit per cycle for fixed-frequency mandates [2] | Never try again while a result is unknown |

## 3. What Razorpay already has

Peak-time attempts are already queued and spread over the next free slot, and there are retry schedules [2], a UPI downtime feed [4], smart routing and an Intelligent Retry Engine in beta [5]. **The gap I see in the public documents:** nothing describes retries that wait for the customer's bank to recover. Razorpay may already do this internally. That is the first thing I would ask.

## 4. What the guard does

| Step | Starting value |
|---|---|
| Pause a bank | Half of at least 20 attempts in 15 minutes failed technically. Small banks: 80% of at least 6 in an hour |
| Do not pause | One merchant, or only retries, explain the failures. Raise an alert instead, and the AI agent opens a case |
| Test | Up to 10 waiting debits after 15 minutes, then every 15-30 minutes. Never a debit's last attempt |
| Reopen | At most 20% of the test failed technically. Low balance counts as "the bank works" |
| Release | 5% of normal speed, then 25%, then normal |
| Give up waiting | When waiting longer would cost the debit one of its attempts |

All values are in `guard/policy.py`. They are my judgement, to be tuned on real data.

## 5. Simulation

The real service code runs through a simulated day: 50,000 debits due 05:00-07:00, the same customers and the same luck for every schedule. **"Never reached"** means no attempt met a working bank that day. It does not mean lost money: some customers would not have had the balance. All rows: [guard_results.csv](guard_results.csv).

| Outage (starts 05:00 unless stated) | Debits at that bank | Never reached: default / 3-hourly / **guard** | Attempts wasted: default / 3-hourly / **guard** |
|---|---|---|---|
| SBI down 1 hour | 11,814 | 0 / 0 / **0** | 5,851 / 5,851 / **51** |
| SBI down 2 hours | 11,814 | 50 / 0 / **0** | 17,658 / 11,807 / **71** |
| SBI down 4 hours | 11,814 | 11,807 / 1 / **0** | 35,435 / 17,665 / **111** |
| SBI down 8 hours | 11,814 | 11,814 / 1 / **0** | 35,442 / 23,569 / **131** |
| SBI down 12 hours | 11,814 | 11,814 / 11,756 / **0** | 35,442 / 47,197 / **11,636** |
| SBI down 4 hours, starts mid-batch | 11,814 | 6,024 / 0 / **0** | 26,441 / 16,143 / **995** |
| SBI stops answering for 4 hours | 11,814 | 11,814 / 11,814 / **278** | 11,814 / 11,814 / **308** |
| SBI 60% failing, 4 hours | 11,814 | 2,602 / 0 / **0** | 19,093 / 10,167 / **87** |
| SBI 40% failing, 4 hours | 11,814 | 745 / 0 / **745** | 11,916 / 6,591 / **11,916** |
| SBI down 1 hour, up 30 minutes, 4 times | 11,814 | 121 / 1 / **19** | 20,451 / 17,609 / **6,861** |
| 5 large banks down 4 hours | 22,528 | 22,517 / 2 / **0** | 67,573 / 33,737 / **485** |
| 10 small banks down 4 hours | 3,439 | 3,436 / 0 / **0** | 10,314 / 5,149 / **480** |
| **20 outages with random bank, start and length (0.5-8 hours)** | 83,524 | 4,553 / 1 / **0** | 33,500 / 43,084 / **1,872** |

The guard column uses the default hourly schedule. The file also has the guard on the 3-hourly schedule.

**What this says**
- **Up to 2 hours:** normal retries recover almost everything. The guard mainly saves attempts, which are then left for customers with low balance.
- **4 to 8 hours:** the default schedule loses almost all of these debits. If the bank answers with failures, the 3-hourly schedule saves them, and so does the guard, with far fewer wasted attempts.
- **12 hours:** both existing schedules lose almost everything; the guard saves the debits (with the guard on the 3-hourly schedule, 112 are still lost).
- **Random outages:** compared debit by debit with the same schedule without the guard, 0 of 83,524 debits were worse off.
- **No outage:** no needless pause in 20 simulated days, 10 of them with every bank failing 10% of the time.

**Where the guard is weak**
- **40% failing:** it stays off and only raises an alert. 745 debits are lost, as without it. The 3-hourly schedule is better here.
- **No answers at all:** 278 debits were already sent before it noticed. Their result stays unknown, so they are not tried again and go to a person.
- **Up and down every hour:** 18 debits never reached the bank that would have without the guard. With the guard on the 3-hourly schedule, 447 met a working bank fewer times.
- **Ten times the volume at the same bank speed:** 5 debits a second is too slow for 117,610 SBI debits. Attempts wasted fell from 71,955 to 27,545, but 17,093 debits met a working bank fewer times, and 418 of them never did. The bank's real speed limit decides this.

## 6. Edge cases

| Case | What happens | Status |
|---|---|---|
| Many banks down together | Each bank is paused alone | Simulated |
| Bank goes up and down | Paused again, released slowly | Simulated |
| Bank stops answering instead of failing | Unknown results count as a warning sign, and are never retried | Simulated |
| Bank only partly down | Above 50% it is paused. Below that: normal schedule and an alert | Simulated |
| Very small bank | Six answers in an hour are enough. With fewer, normal schedule | Simulated |
| Recovery during peak hours | Wait for the next free slot | Simulated |
| Crash, lost, late or double results | See [DEPLOYMENT.md, section 5](DEPLOYMENT.md#5-when-things-go-wrong) | Tested |
| Mandate cancelled while waiting | No further attempt | Tested |
| Merchant runs its own retries | Could get a "bank down / bank back" signal | Not built |
| UPI app down, bank fine | Needs a second guard by app | Not built |
| SIP with a cut-off time | Needs a deadline per debit instead of end of day | Not built |
| Planned bank maintenance | Could come from the downtime feed | Not built |
| "Add balance" reminders during an outage | Should be stopped | Not built |
| Merchant categories exempt from peak hours | Treated like everyone else today | Not built |

## 7. What this does not solve

About 77% of attempts are business declines. The larger opportunity is retrying when the customer is likely to have money. That is the job of Razorpay's Retry Engine. The guard helps it by keeping attempts available.

## Sources (checked 16 December 2026)

1. NPCI, [AutoPay ecosystem statistics](https://www.npci.org.in/product/ecosystem-statistics/autopay), Top 50 Remitter Banks, Mandate Execution. Averages weighted by volume and calculated by me. I read the volumes as millions.
2. Razorpay docs, [UPI subsequent payments](https://razorpay.com/docs/payments/payment-gateway/s2s-integration/recurring-payments/upi/subsequent-payments?preferred-country=IN).
3. RBI, [Digital Payments E-mandate Framework, 2026](https://rbi.org.in/Scripts/NotificationUser.aspx?Id=13374&Mode=0), clause 6(a).
4. Razorpay docs, [Payment downtime](https://razorpay.com/docs/payments/payment-gateway/rainy-day/downtime.md).
5. Razorpay blog, [UPI Autopay with Intelligent Revenue Protect](https://razorpay.com/blog/upi-autopay-with-intelligent-revenue-protect/), 12 March 2026.

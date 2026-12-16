# How it scales, how I know, and how I would deploy it

Sections 1 to 8 are about the guard, the plain code that protects the debits. [Section 9](#9-the-ai-agent-in-production) is about the AI agent.

## The short answer

> **Will it scale?** The decision is made per bank, not per mandate. The guard keeps one hour of counts per bank, split by merchant. It never stores a mandate. The part that grows with volume is recording each attempt safely, and that is designed to split by debit ID. I tested up to four workers on one laptop, not several machines.
>
> **How do I know?** I measured it. On my laptop, two worker processes sent and recorded 3,000 debits a second for 3 minutes, each written to disk before it was sent. Most went out in milliseconds; the slowest 1% waited 1 to 3 seconds. The top 50 banks together average about 1,460 AutoPay attempts a second in the allowed hours (2,695 million attempts in October 2026 [NPCI], 31 days, 16.5 allowed hours a day). Real peaks are higher, and a laptop is not a data centre.
>
> **How would I deploy it?** Not as a new payment system. Razorpay's scheduler stays. Before it sends, it asks: "is this customer's bank paused?" Four small rules decide how debits wait and leave. First on past data, then silently, then on one bank, with an off switch.

## 1. Where it fits

```mermaid
flowchart TD
    S[Razorpay's scheduler: debit is due] --> Q{Is this bank paused?}
    Q -->|no, or no answer in time| P[Send as today]
    Q -->|yes| W[Wait, but never past the hold limit]
    W --> Q
    P --> B[Customer's bank, through NPCI]
    B --> R[Result]
    R --> H[Bank health: one small counter set per bank]
    H --> Q
    H -->|paused or unclear| A[Alert: the AI agent opens a case]
```

- **What Razorpay would add:** the bank-health part (`guard/health.py`, about 170 lines) and four rules in their scheduler: hold limit, test batch, slow release, and merchants taking turns. My versions are in `shard.py` and `policy.py`. From the public documents, their scheduler already queues attempts and spreads them over time.
- **Why I built the rest:** to prove that "pause and resume" stays safe when programs crash, results arrive late or twice, and workers restart. `guard/shard.py` is a working reference, not a proposal to replace their scheduler.
- **The guard can only delay.** The attempt limit, peak windows and normal speed limit sit outside it, so they still hold if it is off or dead.

## 2. "No merchant wants to lose an attempt"

This was the most important design question. Every waiting debit gets a **hold limit**: the latest start that still fits all of its remaining attempts, fully spaced, outside peak hours, before the end of the day. A retry that slips past midnight may still go until 10:00 the next morning, if Razorpay confirms that the notification covers it.

- Default template (3 attempts, 1 hour apart): hold until 21:45 at the latest, then 22:45 and 23:45.
- 3-hourly template (4 attempts): hold until 09:59 at the latest, because the later attempts need the rest of the day.
- Release starts early enough to send everyone at the normal speed, with 15 minutes to spare. A long queue starts earlier: about 16:20 for 11,700 debits, because peak hours do not count.
- If the bank is still down at the limit, the debit goes out as normal. Waiting longer would cost an attempt for certain. Sending gives it at least some chance.
- A merchant who prefers to wait for the bank can choose a later deadline (`hold_days`). Whether the notification allows that must be confirmed by Razorpay.

**What I cannot promise:** that no attempt ever meets a broken bank. The first failures are how we find out, and test batches use real debits. A debit is never used as a test with its last attempt.

## 3. Load, measured

One laptop (Intel 11th generation, 8 logical CPUs, 16 GB RAM), separate processes, every attempt committed to disk before sending, results coming back 1-4 seconds later. Debits fell due at a fixed rate whether or not the service kept up. Raw rows: [load_results.csv](load_results.csv).

I ran each setting twice, and the main one (2 workers, 3,000 a second) a third time after the last fixes. **Every debit was sent in every run, with no rule broken.** The delay of the slowest 1% changed a lot between runs:

| Workers | Debits per second | Debits per run | Typical delay | Slowest 1%: first run / second run | Within my 2-second limit? |
|---|---|---|---|---|---|
| 1 | 1,500 | 270,000 | 4 ms | 0.8 s / 2.0 s | First run only |
| 2 | 1,500 | 270,000 | 5 ms | 0.9 s / 0.8 s | Both |
| 2 | 3,000 | 540,000 | 5 ms | 1.2 s / 3.0 s / 2.5 s | First run only |
| 4 | 3,000 | 540,000 | 9 ms | 1.3 s / 2.0 s | First run only (second: 2.05 s) |
| 4 | 6,000 | 1,080,000 | 10-11 ms | 6.1 s / 1.8 s | Second run only |

- A single extra run with 1 worker at 3,000 a second gave 2.4 s, also over the limit.
- **So the fair claim is:** this laptop sends 3,000 debits a second without a growing queue. Most go out in milliseconds, but about 1 in 100 can wait 1 to 3 seconds. The longest wait in these runs was 5.9 seconds at 3,000 a second and 9.5 seconds at 6,000.
- **Does that matter?** Not for retries that are an hour or more apart. It would matter for a payment with a customer waiting.
- **Why it happens:** I timed every step. The slow moments are database saves, which took up to 2.5 seconds under load. The processor was not the limit: the busiest worker used at most 41% of one core.
- **What I tried:** copying the database log in the background. Six runs showed no clear improvement, so I removed it (they are in the raw rows). Production would use a server database, which must be tested again.
- These runs last 3 minutes, so they contain **first attempts only**. Retries, crashes and double-debit checks are covered by the crash tests in section 5, at lower volume.

| Need | Attempts per second | Compared with 3,000/s |
|---|---|---|
| A 50,000-debit batch over 2 hours | 7 | 430 times less |
| A 500,000-debit batch over 2 hours | 69 | 43 times less |
| Top 50 banks, national average | about 1,460 | 2 times less |

**The real limit is the bank, not this software.** At 5 debits a second per bank (my placeholder), 11,700 waiting SBI debits need 39 minutes. The true limit has to come from NPCI and the bank.

**What this test does not prove:** real bank or NPCI limits, network faults between data centres, failover between machines, replicated databases, or real peaks. The speed limit per bank was switched off for the test, and the mock bank ran on the same laptop.

## 4. What breaks first as volume grows

| Pressure | What happens | What I do |
|---|---|---|
| More debits | Recording attempts is the heavy part | Split by **debit ID**, not by bank. SBI alone is about 23% of volume, so splitting by bank would overload one machine |
| More banks or merchants | More counters | One process for all banks used at most 6% of a core at 3,000/s with 5 merchants. Thousands of merchants were not tested; the next step would be to split it by bank |
| Bank recovers with a long queue | Sudden flood | One speed limit per bank for new and waiting debits, starting at 5%, then 25%, then normal |
| One large merchant | Others wait behind it | Merchants take turns inside each bank's queue |

| On my laptop | In production |
|---|---|
| HTTP intake | Existing scheduler, or Kafka keyed by debit ID |
| One SQLite file per worker | Partitioned Postgres or the existing attempts table |
| Bank-health process | One small service with a standby. Workers keep its last answer for 5 seconds |
| Exclusive file lock | Database lease with a version number, so two workers never own the same debits |

## 5. When things go wrong

| Failure | What happens | Checked by |
|---|---|---|
| Guard dies during an outage | After 5 seconds, debits follow the normal schedule, at the normal speed. **Some attempts then meet the broken bank.** When the guard restarts, it remembers which banks were paused | Tests, and killed on purpose while running |
| Worker dies between "recorded" and "sent" | Status is asked with the same reference. If the bank has no record at the second check (15 minutes), the same reference is sent once more. Safe only if the bank treats one reference as one payment, which Razorpay must confirm | Crash tests |
| Every waiting debit is on its last attempt | No test is possible. They wait until their limit, even if the bank is back. Ordinary UPI traffic as a signal would fix this | Known limit |
| Result never arrives | **No new attempt is made.** Three status checks, then a person is told | Crash tests |
| Result arrives twice, late or out of order | Counted once | Crash tests |
| Bank says "failed", later "paid" | Remaining retries are cancelled. If another attempt had already gone out, an alert asks for reconciliation or refund | Unit tests |
| Mandate cancelled while waiting or in flight | No new attempt | Crash tests |
| Only one merchant, or only retries, fail at a bank | The bank is **not** paused. An alert is raised, and the AI agent opens a case | Unit tests; merchant case also tried live |
| Our own status service fails | Banks are not blamed for it, and nothing is retried | Unit test |
| Low balance | Counts as "bank is working" | Unit tests |
| Two workers start on the same data | The second one cannot open it | Unit test |
| Service was down all night | Debits more than 10 hours past their deadline are not sent. A person is told | Unit test |

"A person is told" means it is saved in the database and shown on the live page. Sending it to a pager or ticket tool is not built.

**How I tested it.** A mock bank keeps its own books, and every check reads those, not my database. In simulated random days with lost, late and double answers, I stopped and restarted the worker code 4,762 times over 302,340 attempts. **No rule was broken.**
A separate test hard-kills the real processes while banks go up and down. In the last run: 40 kills, 5,000 debits, 11,955 attempts: **no double debit, no debit lost, and our records matched the bank's books.** 45 debits without a final answer were left for a person ([log](crash_test.txt)).

## 6. Rollout

| Step | What happens | Go on only if | Otherwise |
|---|---|---|---|
| 0. Look back (no live change) | Run the logic of `guard/backtest.py` on 6-12 months of attempts, bank by bank (the tool reads a file into memory, so a gateway's full volume belongs in its data warehouse) | At most 5% needless pauses, and at least 10 debits per 100,000 that only the guard could have saved, not the 3-hourly schedule | **Stop.** Offer the 3-hourly template instead |
| 1. Silent | It decides, nobody acts on it | It has seen at least 3 real outages, and paused no healthy bank | Tune, or stop |
| 2. One bank, one willing merchant | Random half of the debits may wait (`pilot_banks`, `pilot_merchants`, `pilot_share` in `policy.py`) | Zero double debits caused by us, no debit expired because it waited, fewer debits that lost every attempt | Switch off |
| 3. Widen | More banks, then more merchants | Same checks at each step | Back one step |

- The numbers are my starting values, for Razorpay to change **before** looking at the data.
- The pilot ends after a number of outages, not after a number of weeks. A quiet month proves nothing.
- The half without the guard also keeps showing whether the bank is up.
- **Off switch:** one for the whole service. It survives a restart. Debits then follow the normal schedule at the normal speed.

## 7. How we would know it works

| Measure | Why | Alarm |
|---|---|---|
| Debits that lost every attempt while their bank was down | The reason to build it | Not lower than in the half without the guard |
| Double debits | Must never happen | Any |
| Pauses where the bank was mostly answering | Guard is needless or wrong | More than 5% of pauses |
| Oldest waiting debit | Something is stuck | Past its hold limit |
| Attempts without a result | Bank or webhook problem | Rising |

## 8. What only Razorpay can answer

1. How long do outages at each bank really last? **This decides whether the guard is worth building.**
2. Does the retry system already wait for the bank to recover?
3. How fast may each bank be sent AutoPay debits?
4. Which error codes mean "the customer's bank failed"? The guard depends on this list.
5. How long does a pre-debit notification stay valid?
6. Can ordinary UPI payments be used as the health signal? Then pauses could end without spending AutoPay attempts as tests. The service already accepts such a signal.

## 9. The AI agent in production

**Will it scale?** Its work grows with the number of incidents, not with the number of debits. One case takes about 8 AI calls, roughly $0.30 at API list price, whether 100 or 100,000 debits failed.

| On my laptop | In production |
|---|---|
| Claude through the Claude Code program | Claude API or Claude Agent SDK, with the same read-only checks as tools |
| Checks read the live worker databases, without an index on the sending time | A read-only copy of the attempts table, so the agent can never slow down payments |
| Cases in one JSON file, at most 3 open, the rest wait in line | A database table and a queue |
| Approve button on a page without login | The existing ticket or chat tool, with named approvers |
| Replies typed on the page | The support mailbox, matched to the case by ticket number |

| When this goes wrong | What happens |
|---|---|
| AI is down, slow or over its limit | The person gets the facts and a plain template message. The guard does not notice |
| AI decides something the data does not support | Code refuses it and says why. After three refusals, a person takes over |
| A reply tries to give the agent orders | It can still only lead to one of six steps, and each message needs approval |
| Payments recover while a message waits for approval | Code checks again at the moment of approval |
| Nobody answers | The agent looks again every 45 minutes. After four looks, a person is told to call |
| The agent is switched off | No new cases. Each open case goes to a person at its next step. The guard keeps running |

**Before real use:** replies may contain personal data, so Razorpay must decide what may be sent to an AI provider. The checks themselves send counts, error codes, merchant codes and reference numbers, and no customer data.

| Step | Go on only if |
|---|---|
| 1. Replay past incidents with their real replies | No case closed wrongly, no false accusation, and people agree with at least 9 of 10 decisions |
| 2. Silent drafts on live incidents | Approvers would have sent most drafts with small changes or none |
| 3. One bank, one team, every message approved | The time from "it is fixed" to a checked answer goes down |

These limits are my starting values, for Razorpay to change before looking at the data.

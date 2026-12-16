# Attempt Guard for UPI AutoPay

**When a customer's bank goes down, simple code stops wasting that customer's few AutoPay attempts and retries when the bank is back. When the cause is unclear, AI reads the facts, says who probably has to act, and drafts the message for a person to send.**

![The live page during a made-up SBI outage: SBI is paused, other banks run normally](docs/dashboard.jpg)

**Tamsa Karwa** · [tamsakarwa@gmail.com](mailto:tamsakarwa@gmail.com)

## The problem

UPI AutoPay lets a customer approve automatic payments, such as a subscription. Each approval is called a mandate. I work in payment operations with AutoPay. One notification covers at most four attempts, and none are allowed at peak hours (10:00-13:00, 17:00-21:30). Razorpay's documented default retries 1 hour after a failure, then 1 hour after that: 3 attempts. If the bank is down for four hours, all attempts can be gone before it is back, and nobody can manage 50,000 mandates by hand.

## How it works

```mermaid
flowchart LR
    D[Debit is due] --> Q{Bank healthy?}
    Q -->|yes| S[Send]
    Q -->|no| W[Wait, but only while all remaining attempts still fit]
    W -->|small test every 15-30 min succeeds| P[Release slowly] --> S
    S --> R[Result] --> Q
    R -->|paused or unclear| L[Alert] --> A[A person asks AI for a write-up, checks it and sends it]
```

The payment path has **no AI**. The guard can only delay an attempt. If it dies, debits follow the normal schedule until it is back.

**One AI case from my test.** Almost every failed attempt (1,016 of 1,027) carried the error code "bank_down". The AI compared the groups and did not accept that code as the cause:

> Attempt number 1: 11 of 778 failed. Attempt number 2: 814 of 814 failed. Attempt number 3: 202 of 202 failed. [...] This points to our retry path for SBI, not to the bank or one merchant.

It was right: the test had broken only the retries. My prompt explains how to compare groups, and the guard's own rules can also flag this pattern. What AI adds is the written explanation and a draft that is ready to check. Code then checks that every figure in the draft exists in the records. That does not prove the conclusion, so a person reads it before sending.

## Results

Everything below uses made-up debits and a mock bank. Bank sizes and everyday failure rates come from NPCI's October 2026 data.

| Question | Answer |
|---|---|
| SBI down 4 hours, 11,814 SBI debits: how many never reach a working bank? | Default schedule **11,807**, 3-hourly schedule 1, with guard **0** |
| Same question for 20 random outages (83,524 debits) | Default 4,553, 3-hourly 1, with guard **0** |
| Attempts wasted in the 4-hour outage | Default 35,435, 3-hourly 17,665, with guard **111** |
| How much load can it take? | **3,000 debits a second on one laptop**, about twice the national average for AutoPay. Most go out in milliseconds; the slowest 1% waited 1 to 3 seconds ([all runs, including the ones that missed my limit](docs/DEPLOYMENT.md#3-load-measured)) |
| Is it safe when it crashes? | I killed its processes 40 times while 5,000 debits ran: **no double debit, none lost** |
| Does the AI find the right owner? | Right in 12 of 12 small test cases, one run. In 5 of them more than one answer was accepted, and the cases were clear-cut. This shows that it works, not how good it is ([all cases](docs/ai_eval.json)) |
| Did everything work? | **No.** My first design let AI decide the holds. It [missed its own pass mark](agent_study/README.md), so that job went to plain code |

**If the bank answers with failures, Razorpay's existing 3-hourly schedule already avoids almost all of this loss** in my simulated early-morning outages of up to 8 hours. Offering it to more merchants is the first step, and needs no new software. The guard adds far fewer wasted attempts, and helps in longer outages and when the bank does not answer at all.

**Where the guard does not help:** when only 40% of SBI attempts fail, it stays off and 745 debits are lost, the same as without it. The 3-hourly schedule loses none. More weak spots are in the [product plan](docs/PRODUCT_PLAN.md#5-simulation).

## How it scales, and how I would deploy it

The full answer is in **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)**. In short: one decision per bank, not per mandate. Razorpay's scheduler stays. It asks whether the bank is paused before sending, and gets four new rules for waiting and releasing. Start with past data, then run silently, then one bank, with an off switch. Each step has a number that can stop it.

Whether it is worth building depends on how long real outages last. Only Razorpay's data can tell, so I built a [tool that reads past attempts](guard/backtest.py). It counts only debits that the 3-hourly schedule would **not** have saved, and it can answer "do not build this".

## Real, made-up, missing

- **Real:** the service, its databases and processes, the crash and load tests, the AI calls.
- **Made-up:** all debits, merchants, outages and bank answers.
- **Missing:** any connection to Razorpay or a bank, login and access control, running on several machines.

## Who did what

Claude wrote most of the code and tests. I brought the problem, checked the labels of the first experiment, and questioned the design, because manual approval cannot work for 50,000 debits a day. Separate AI reviews found over 30 code problems, which were fixed or written down as limits.

## Run it

Tested on Windows with Python 3.14. Nothing to install for the demo.

```powershell
python -m guard.gateway --demo
```

Open http://127.0.0.1:8400 and try to break it. The AI button needs [Claude Code](https://claude.com/claude-code) with a login; without it, you get a plain template.

```powershell
python -m unittest test_guard
python -m guard.backtest --make-sample sample.csv
python -m guard.backtest sample.csv
```

## Read more

[Deployment and scale](docs/DEPLOYMENT.md) · [Product plan and edge cases](docs/PRODUCT_PLAN.md) · [The first AI experiment](agent_study/README.md)

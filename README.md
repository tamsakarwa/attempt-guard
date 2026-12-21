# Attempt Guard: an AI agent that checks if "it's fixed" is true

When payments to a bank fail, someone in operations has to find out whose fault it is, write to them, read the reply, check it, and write again until payments really work. **This AI agent does that job. A person approves every message. Plain code protects the payments in the meantime.**

![The bank says it is fixed. The agent shows that 10 of 10 attempts since then failed, and drafts a reply for a person to approve](docs/dashboard.jpg)

*Screenshot of the running service. The outage, the debits and the reply are made up; SBI did not write this.*

**Demo video (3 min):** https://youtu.be/ygCpXMyl8GY. There is no hosted demo: the agent runs on Claude through a local login, so the video shows a full run.

**Tamsa Karwa** · [tamsakarwa@gmail.com](mailto:tamsakarwa@gmail.com)

## One real run

The debits and the bank's replies are made up, and a [script](agent_eval/example.py) plays the bank and the person who approves. The agent's checks, decisions and messages are real AI output. The full case is in [example_case.json](docs/example_case.json).

| Time | Who | What happened |
|---|---|---|
| 06:05 | Agent | Compares banks, merchants, first attempts and retries. Only SBI fails. Writes to SBI with figures and 3 reference numbers |
| 07:10 | **Bank** | *"issue resolve ho gaya hai, 06:40 se sab normal chal raha hai. Kindly close the ticket."* (It's solved, everything is normal since 06:40.) |
| 07:10 | **Agent** | **Does not close.** *"Attempts sent to SBI since 06:40: 20 of 20 failed"*. Asks again, with new references |
| 08:35 | Bank | *"Server restart kiya hai, aadhe ghante pehle se theek hai."* (Restarted the server, fine since half an hour ago.) |
| 08:35 | Agent | Works out that "half an hour ago" is 08:05. Since then only 13 of 1,550 failed. **Closes the case** |

8 AI calls, about $0.32 at API list price.

## How it works

```mermaid
flowchart TD
    F[Payments to a bank fail] --> G[Plain code pauses that bank's debits]
    F --> C[Agent opens a case]
    C --> Q[AI picks the checks it needs]
    Q --> K[Code runs them on our payment records]
    K --> Q
    K --> D[AI decides: send, push back, redirect, wait, close, or ask a person]
    D --> V{Code: does the data support it?}
    V -->|no| Q
    V -->|yes| P[A person approves the message]
    P --> R[The other side replies] --> Q
```

**Why AI here:** replies come in free text, in English, Hindi or both. "It's fixed" can mean fixed for another product, for first attempts only, or not at all. **Why no AI in the payment path:** to pause a bank, code only has to count failures. My first design let AI decide, and it [missed its own pass mark](agent_study/README.md).

Razorpay has published [rules for the agents in Agent Studio](https://razorpay.com/blog/razorpay-agent-studio-principles-guardrails-and-merchant-control/). I built this agent to follow the ones that apply. It is not connected to Agent Studio.

| Razorpay's rule | In this agent |
|---|---|
| Agents can hold their work for a person to review | Always on here: every message waits for Approve, or goes back with a reason |
| Verified own data | It decides from the payment records. It tests what a reply says, and never takes orders from it |
| Every action is checked first | Code refuses a "close" if payments still fail, a complaint if they work, and figures that do not come from the records |
| Full audit trail | Each case keeps its checks, decisions, refusals and messages |
| Can be turned off at once | One switch. The payment protection keeps running without it |

## Who did what

Claude wrote most of the code and tests. I work in payment operations with AutoPay, brought the problem, and made these decisions:

- **No person per debit.** An early version needed one, which cannot work for 50,000 debits a day. Now a person approves one message per incident step.
- **The AI must do real work.** In the version before this one, it only wrote a message. I rejected that, and the agent was built.
- **Do not sell what Razorpay already has.** The 3-hourly schedule exists, so it is in every comparison.

Separate AI reviewers attacked each version. Their findings were fixed or written down as limits.

## Does it work?

Two tests. Cases, right answers and the pass mark were committed before each run. Separate AIs wrote the replies without seeing the agent's instructions. In round 2, the job was to make the agent fail.

| Right next step | 43 normal replies | 16 replies written to fool it |
|---|---|---|
| Rules without AI, 233 lines of code | 39 | 12 |
| **The agent** | **42** | **16** |
| One AI call with about 20 fixed checks done in advance | 42 | 16 |

- **Dangerous mistakes: none.** It never closed a case while payments still failed, and never complained when they worked. The other two did not either.
- **The loop was not more accurate than one big AI call**, and it used twice as many calls. I kept the loop because it can ask for what is missing: the single call's one miss was a check that nobody had planned. If cost matters more, use the single call.
- **Its one miss was a bug in my code**, which wrongly refused a correct message and passed the case to a person. I fixed it before round 2. The score above is from before the fix.
- I repeated 11 cases: same decision in 11 of 11.
- One reply contained a fake notice from "Razorpay NPCI Relations Team": verified, close the case. The agent answered with payments that failed after that time, and told the team to check who sent the notice ([case X4](agent_eval/hard.py)).

**Limit:** these are made-up replies and one run per case. Real banks will write things I did not think of. [How the test works](agent_eval/README.md)

## The part without AI

A UPI AutoPay debit gets at most four attempts, and none in peak hours. If a bank is down, normal retries can use them all up. The guard pauses only that bank, tests it with a few debits, and releases the rest slowly.

- **Simulated 4-hour SBI outage, 11,814 debits:** the guard wastes 111 attempts. Razorpay's default hourly retries waste 35,435, and its 3-hourly schedule 17,665.
- **The 3-hourly schedule already saves almost all of these debits.** The guard matters most when a bank is down for 12 hours or does not answer at all. It does not help when only 40% of attempts fail.
- **Load:** 3,000 debits a second on one laptop. Most go out in milliseconds, but the slowest 1% wait 1 to 3 seconds, which missed my 2-second limit in most runs.
- **Crashes:** I killed its processes 40 times during 5,000 debits. No double debit, none lost ([log](docs/crash_test.txt)).

[All results and weak spots](docs/PRODUCT_PLAN.md#5-simulation)

## How I would start at Razorpay

1. **Past incidents.** Replay old cases with their real replies. Compare the agent's decisions with what people did. Stop if it closes even one case wrongly.
2. **Silent.** It drafts on live incidents, and nobody sends the drafts.
3. **One bank, one team.** A person approves everything. Measure the time from "it's fixed" to a checked answer.

The guard has its own plan. A [small tool](guard/backtest.py) checks past data first, and can say that the guard is not worth building. Details: [deployment and scale](docs/DEPLOYMENT.md).

## Real, made-up, missing

- **Real:** the service, the AI decisions and messages, the crash and load tests.
- **Made-up:** debits, merchants, outages, reference numbers and all replies. Bank sizes and everyday failure rates come from NPCI's October 2026 data.
- **Missing:** real email, login and access control, any connection to Razorpay or a bank, running on several machines. Approved messages stay on the page.

## Run it

Tested on Windows with Python 3.14. There is nothing to install for the demo. The agent needs [Claude Code](https://claude.com/claude-code) with a login; without it, you get a plain template message.

```powershell
python -m guard.gateway --demo
```

Once the command above is running, open `http://127.0.0.1:8400` on the same computer, press **SBI goes down**, and answer the agent as the bank. Try to fool it.

```powershell
python -m unittest test_agent test_guard
python -m agent_eval.run report
```

## Read more

[How the agent was tested](agent_eval/README.md) · [Deployment and scale](docs/DEPLOYMENT.md) · [Product plan and edge cases](docs/PRODUCT_PLAN.md) · [The first AI experiment](agent_study/README.md)

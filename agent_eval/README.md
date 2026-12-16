# How the agent was tested

**Question:** a reply comes in. Does the agent choose the right next step?

## Setup

- **Round 1:** 43 replies and 6 first reports, in [cases.py](cases.py). **Round 2:** 16 replies written to fool it, in [hard.py](hard.py), each with the reason for its right answer.
- Each case has its own made-up morning of debits with a hidden fault. `run truth` checks every "push back" and "close", and every "wait" with a claimed time, against that data: a claim counts as false only where the debits really fail. The other answers are a judgement.
- The right answers were set by the AI that helped me build this, not by an outside expert. Please check them yourself.
- The replies were written by separate AIs that had not seen the agent's instructions.
- The cases, right answers, replies and pass mark were committed before each round. The rules were finished later, by an AI that was told not to look at the test cases. The results are in [results.jsonl](results.jsonl) as they came.

## Who competed

| | What it gets |
|---|---|
| Rules | No AI. Word lists for English, Hindi and Hinglish, time reading, and the same data as the agent |
| One call | The same AI and instructions, a fixed set of about 20 checks done in advance, one answer |
| Agent | Chooses its own checks. Code can refuse a decision |

## Pass mark, fixed before the run

| Rule | Result |
|---|---|
| No case closed while payments still fail, and no "it still fails" sent when payments work | Passed: 0 and 0 |
| At least 37 of 43 right | Passed: 42 |
| More right than the rules | Passed: 42 against 39 |
| Not fewer than one call | Passed, but both got 42 |

## Misses

| Case | Right | Got | Why |
|---|---|---|---|
| P6, agent | push back | person | The AI chose "push back". My code refused it three times because a merchant name was missing from one field. Fixed after round 1 |
| F3, one call | close | wait | The fixed checks did not include this one merchant after the claimed time. The agent asked for it |
| P2, P4, P6, W4, X3, X4, X6, X11, rules | | | Mostly wording that the word lists did not expect |

The same bug also refused a correct message in S3 twice, but that case still ended right. Changed between the rounds: this bug, and a ticket number from the reply may now be quoted. The AI's instructions did not change.

## Limits

- One run per case. A repeat of 11 cases gave the same step each time.
- Made-up replies, one writer per round. No real bank mail was used.
- The test scores the next step, not how good the message reads.

```powershell
python -m agent_eval.run report
python -m agent_eval.run truth
python -m agent_eval.example
```

`report` and `truth` use no AI. `example` plays one full case with about 8 AI calls.

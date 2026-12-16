# The first experiment: can AI decide when to hold debits?

This is where the project started. **The answer was no, not as the main decision-maker**, and that is why the guard is plain code.

- 60 made-up fault types in UPI AutoPay (bank, app, merchant, gateway, traps where nothing is wrong), 3 versions of each.
- Claude Opus and a set of rules got the same facts. I tuned on 14 types, froze everything with file hashes, then tested once on the other 46.
- The pass mark was fixed before the test: AI must beat the rules overall.

| On unseen cases | AI | Rules |
|---|---|---|
| Right action, all faults | 67% | 62% (not a reliable difference: 10 wins, 7 losses, p = 0.31) |
| Right action, known faults | 68% | **77%** (ranges overlap) |
| Right action, unclear faults | **65%** | 49% (ranges overlap) |
| Right next step after a partner's reply (31 replies) | **74%** | 45% (p = 0.022) |
| Median time to the right action | 562 min | **435 min** |

**The pass mark was missed.** 59 of 63 holds or stops also needed a person's approval, with a median wait of 285 minutes. That cannot work with 50,000 debits a day.

**Limits:** the cases are made up. Claude drafted them and the labels; I checked the labels, and a second blind labeller has not. There was one run per case, so I cannot say how stable the answers are. The AI made one call on collected facts. It did not choose its own tools. Any savings in the replay come from holding automatically, and the rules get the same savings.

**One change after the test:** I blanked the `modelled_on` column in `incidents.csv` before publishing. The cases, labels and results did not change, but that file no longer matches its hash in `freeze.json`.

Files: [SPEC.md](SPEC.md) (the design and the pass mark), [RESULTS.md](RESULTS.md) (all numbers), [labels_log.md](labels_log.md), [eval_runs.md](eval_runs.md), [demo/T48.html](demo/T48.html) (one case where the AI was right and the rules were wrong, chosen for that reason).

Run the offline tests from this folder: `pip install -r requirements.txt`, then `python sim_normal.py` and `python -m unittest discover -p "test_*.py"`.

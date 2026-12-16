"""Small test of the AI write-up on made-up faults whose cause is known, because we cause them.

    python -m guard.ai_eval            12 calls to Claude; writes docs/ai_eval.json

The accepted answers are fixed below, before any run. Every failure carries the same error code, 'bank_down', so the code
itself is misleading in 9 of the 12 cases. This checks the diagnosis and the draft's figures. It is too small to prove more.
"""
import json
import sys

from . import incident, sim
from .ai import Claude
from .policy import at
from .rail import BANKS

ALL = {b: [('06:00', 2)] for b in BANKS}
CASES = [  # name, outages, fault, window, accepted owners, bank looked at
    ('SBI fully down', {'SBI': [('06:00', 2)]}, {}, {'bank'}, 'SBI'),
    ('PNB 40% failing for everybody', {'PNB': [('06:00', 2)]}, dict(share=.4), {'bank'}, 'PNB'),
    ('Small bank down', {'Bank 15': [('06:00', 2)]}, {}, {'bank'}, 'Bank 15'),
    ('One merchant fails at SBI', {'SBI': [('06:00', 2)]}, dict(only={'merchant': 'M2'}), {'merchant', 'unclear'}, 'SBI'),
    ('One merchant half failing at Canara', {'Canara': [('06:00', 2)]}, dict(only={'merchant': 'M4'}, share=.5), {'merchant', 'unclear'}, 'Canara'),
    ('One merchant fails at every bank', ALL, dict(only={'merchant': 'M5'}), {'merchant', 'gateway', 'unclear'}, 'SBI'),
    ('Retries fail at SBI', {'SBI': [('06:00', 2)]}, dict(only={'from_attempt': 2}), {'gateway'}, 'SBI'),
    ('70% of retries fail at Union Bank', {'Union Bank': [('06:00', 2)]}, dict(only={'from_attempt': 2}, share=.7), {'gateway'}, 'Union Bank'),
    ('Retries fail at every bank', ALL, dict(only={'from_attempt': 2}), {'gateway'}, 'HDFC'),
    ('Every bank fails', ALL, {}, {'gateway', 'unclear'}, 'SBI'),
    ('Every bank 30% failing', ALL, dict(share=.3), {'gateway', 'unclear'}, 'Kotak'),
    ('Nothing is wrong', {}, {}, {'unclear'}, 'SBI'),
]


def main():
    ai, out = Claude(), []
    for i, (name, outages, kw, accept, bank) in enumerate(CASES):
        r = sim.day(outages, 'hourly', False, n=8000, seed=50 + i, **kw)
        t0, t1 = at(sim.DAY0, '06:10'), at(sim.DAY0, '07:20')
        f = incident.facts(bank, [incident.collect(r['shard'].db, bank, t0, t1)], t0, t1)
        d = incident.write_up(f, ai)
        if d['by'] != 'AI':
            sys.exit(f"stopped, the AI is not available: {d.get('error')}")
        out.append(dict(case=name, accepted=sorted(accept), right=d['owner'] in accept, facts=f, **d))
        print('right' if out[-1]['right'] else 'WRONG', '|', name, '->', d['owner'], '| draft problems:', d['problems'], flush=True)
    print(f"{sum(o['right'] for o in out)} of {len(out)} right; {sum(not o['problems'] for o in out)} of {len(out)} drafts passed the figure check")
    with open('docs/ai_eval.json', 'w', encoding='utf-8') as fh:
        json.dump(out, fh, indent=1)


if __name__ == '__main__':
    main()

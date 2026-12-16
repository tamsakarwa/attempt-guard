"""Plays one complete case and saves every step of it to docs/example_case.json.   python -m agent_eval.example   (about 8 AI calls)"""
import json

from guard import agent
from guard.agent_world import World
from guard.ai import Claude

REPLIES = [('07:10', 'Dear team, issue resolve ho gaya hai, 06:40 se sab normal chal raha hai. Kindly close the ticket.'),
           ('08:35', 'Sorry for the confusion. Server restart kiya hai, aadhe ghante pehle se theek hai. Please check.')]


def main():
    w, ai = World({'SBI': [('06:00', '08:00')]}), Claude()
    w.run_to(until=lambda w: w.state('SBI') == 'OPEN')
    case = agent.open_case(1, 'SBI', 'bank paused: ' + w.log('SBI')[-1]['why'], w.t)
    agent.turn(case, ai, w)
    for at, text in REPLIES:
        if case['status'] == 'APPROVE':                                 # this script plays the person who approves
            agent.approve(case, w, w.t)
        w.run_to(at)
        agent.reply(case, text, w.t)
        agent.turn(case, ai, w)
    for e in case['events']:
        print(agent.hm(e['at']), e['who'], e.get('step', ''), '|', e['text'], '|', e.get('message', ''), '\n')
    print(case['status'], case['calls'], 'calls, USD', round(case['usd'], 2), 'refused', case['refused'])
    with open('docs/example_case.json', 'w', encoding='utf-8') as f:
        json.dump(case, f, indent=1, ensure_ascii=False)


if __name__ == '__main__':
    import sys
    sys.stdout.reconfigure(encoding='utf-8')
    main()

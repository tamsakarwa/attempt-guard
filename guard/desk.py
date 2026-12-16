"""Keeps the agent's cases: opens them on an alert, wakes the agent, saves everything to cases.json.

It runs beside the payments and never in their way: if it stops, debits go on as before.
"""
import json
import os
import queue
import threading

from . import agent

MAX_OPEN, WAIT_S, MAX_NUDGES = 3, 2700, 4                               # more alerts at once wait for a free place: probably one cause
ENDED = ('CLOSED', 'PERSON')
ME = 'our operations person'


class Desk:
    def __init__(self, folder, source, ai, log=print):
        self.path, self.off = os.path.join(folder, 'cases.json'), os.path.join(folder, 'agent.off')
        self.src, self.ai, self.log, self.lock = source, ai, log, threading.RLock()
        self.cases, self.seen, self.pending, self.work = [], set(), {}, queue.Queue()
        if os.path.exists(self.path):
            with open(self.path, encoding='utf-8') as f:
                s = json.load(f)
            self.cases, self.seen, self.pending = s['cases'], {tuple(x) for x in s['seen']}, s.get('pending', {})
            for c in self.cases:
                if c['status'] == 'WORKING':                            # stopped in the middle of a turn: do that turn again
                    self.work.put(c['id'])
        threading.Thread(target=self._run, daemon=True).start()

    def save(self):
        with self.lock:
            with open(self.path + '.new', 'w', encoding='utf-8') as f:
                json.dump(dict(cases=self.cases, seen=sorted(self.seen)[-500:], pending=self.pending), f)
            os.replace(self.path + '.new', self.path)

    def on(self):
        return not os.path.exists(self.off)

    def switch(self, on):
        if on and os.path.exists(self.off):
            os.remove(self.off)
        if not on:
            open(self.off, 'w').close()
        return bool(on)

    def get(self, i):
        c = next((c for c in self.cases if c['id'] == i), None)
        if c is None:
            raise ValueError('no such case')
        return c

    def look(self, log, now):
        """Called about once a second with the guard's log. Opens cases and wakes waiting ones."""
        with self.lock:
            live, changed = [c for c in self.cases if c['status'] not in ENDED], False
            for e in sorted(log, key=lambda e: e['at']):
                key = (e['at'], e['bank'], e['state'])
                if key in self.seen or e['bank'] == 'service':
                    continue
                self.seen.add(key)
                changed = True
                text = dict(OPEN='bank paused: ', WATCH='look at this: ', RAMP='restarting slowly: ', CLOSED='back to ')[e['state']] + e['why']
                mine = next((c for c in live if c['bank'] == e['bank']), None)
                if mine:
                    agent.note(mine, e['at'], 'guard', text)
                    if e['state'] == 'CLOSED' and mine['status'] == 'WAITING':
                        self.wake(mine)
                elif e['state'] == 'CLOSED':
                    self.pending.pop(e['bank'], None)
                elif e['state'] in ('OPEN', 'WATCH') and not e['why'].startswith('remembered'):
                    self.pending[e['bank']] = [e['at'], text]
                    if len(live) >= MAX_OPEN:
                        agent.note(live[-1], e['at'], 'guard', f"{e['bank']} too: {text}")
            for bank, (t, text) in list(self.pending.items()):          # switched off or no free place: the alert waits while the bank is paused, others two hours
                if now > t + 7200 and self.src.state(bank) == 'CLOSED':
                    changed = bool(self.pending.pop(bank))
                elif self.on() and len(live) < MAX_OPEN:
                    del self.pending[bank]
                    c = agent.open_case(len(self.cases) + 1, bank, text, t)
                    self.cases.append(c)
                    live.append(c)
                    self.wake(c)
                    changed = True
            for c in live:
                if c['status'] == 'WAITING' and c.get('wake_at') and now >= c['wake_at'] and self.on():
                    agent.note(c, now, 'clock', 'no news for a while: look again')
                    self.wake(c)
                    changed = True
            if changed:
                self.save()

    def wake(self, c):
        c.update(status='WORKING', wake_at=None)
        self.work.put(c['id'])

    def _run(self):
        while True:
            i = self.work.get()
            try:
                self._turn(self.get(i))
            except Exception as e:                                      # nothing in here may stop the desk
                self.log(f'{i}: {e}')

    def _turn(self, live):
        with self.lock:
            if live['status'] != 'WORKING':
                return
            if not self.on():
                agent.note(live, self.src.now(), 'code', 'the agent is switched off: a person takes over')
                live['status'] = 'PERSON'
                return self.save()
            c = json.loads(json.dumps(live))                            # the agent works on a copy, so people can act meanwhile
            before = len(c['events'])

        def show():                                                     # checks appear on the page while the agent works
            with self.lock:
                live['checks'], live['refs'] = json.loads(json.dumps([c['checks'], c['refs']]))
        try:
            agent.turn(c, self.ai, self.src, show)
        except Exception as e:                                          # no login, plan limit, timeout, bad answer
            try:
                agent.template(c, self.src, self.src.now(), str(e)[:120])
            except Exception:                                           # not even our own records answer
                agent.note(c, self.src.now(), 'code', f'no AI and no data: a person takes over ({str(e)[:120]})')
                c['status'] = 'PERSON'
        with self.lock:
            news = live['events'][before:]
            if live['status'] != 'WORKING':                             # a person ended the case meanwhile
                return
            if any(e.get('reply') for e in news):                       # a reply came while the agent was thinking: think again
                live.update({k: c[k] for k in ('checks', 'refs', 'calls', 'usd', 'turns', 'nudges', 'refused')})
                self.wake(live)
            else:
                c['events'] = c['events'][:before] + news + c['events'][before:]
                live.update(c)
                if live['status'] == 'WAITING' and live['nudges'] >= MAX_NUDGES:     # hours of silence: do not keep a place for nothing
                    agent.note(live, self.src.now(), 'code', 'no answer after several looks: a person should call them')
                    live['status'] = 'PERSON'
                elif live['status'] == 'WAITING':
                    live['wake_at'] = self.src.now() + WAIT_S
            self.save()

    # -- buttons ------------------------------------------------------------------------------------------------
    def approve(self, i):
        with self.lock:
            c, now = self.get(i), self.src.now()
            if agent.approve(c, self.src, now) == 'WORKING':
                self.wake(c)
            else:
                c['wake_at'] = now + WAIT_S
            self.save()
            return c['status']

    def reject(self, i, why=''):
        with self.lock:
            c = self.get(i)
            if c['status'] != 'APPROVE':
                raise ValueError('nothing to reject')
            agent.note(c, self.src.now(), ME, f"did not approve the {c['draft']['step']} to {c['draft']['to']}. Reason: {str(why)[:500] or 'none given'}")
            c['draft'] = None
            self.wake(c)
            self.save()

    def reply(self, i, text):
        with self.lock:
            c = self.get(i)
            before = c['status']
            agent.reply(c, text, self.src.now())
            if before in ('WAITING', 'APPROVE'):
                self.wake(c)
            self.save()

    def done(self, i):
        """A person ends the case."""
        with self.lock:
            c = self.get(i)
            agent.note(c, self.src.now(), ME, 'closed the case')
            c.update(status='CLOSED', draft=None)
            self.save()

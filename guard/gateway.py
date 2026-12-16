"""Starts the whole service on this computer and shows it at http://127.0.0.1:8400

    python -m guard.gateway --demo          3,000 made-up debits, SBI goes down, clock runs 60x

Intake:  POST /debits   [[id, merchant, bank, amount in paise, "hourly" | "3-hourly", first attempt time (epoch seconds)], ...]
         answered 'ok' only after every row is on disk; sending the same batch again is safe
         POST /stop     debit id (mandate revoked or cancelled)
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .ai import Claude
from .desk import Desk
from .net import Client, Clock, serve
from .policy import TEMPLATES, hm
from .procs import shard_of
from .shard import validate


class Service:
    def __init__(self, folder, shards=2, port=8400, speed=1.0, t0=None, cfg=None, seed=7, lose=.005, dup=.01):
        self.folder, self.n, self.port, self.notes = folder, shards, port, []
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, 'run.json')
        if not os.path.exists(path):
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(dict(shards=shards, port=port, speed=speed, t0=t0 or time.time(), wall0=time.time(), cfg=cfg or {}, seed=seed,
                               lose=lose, dup=dup), f)
        r = json.load(open(path, encoding='utf-8'))
        self.n, self.port = r['shards'], r['port']
        self.clock = Clock(r['t0'], r['wall0'], r['speed'])
        self.local, self.pool, self.readers = threading.local(), ThreadPoolExecutor(self.n), ThreadPoolExecutor(self.n)
        self.procs, self.stopping, self.desk = {}, False, None
        for name in ['bank', 'health'] + [f'worker {i}' for i in range(self.n)]:
            self._start(name)
        self._wait()
        threading.Thread(target=self._supervise, daemon=True).start()

    # -- processes --------------------------------------------------------------------------------------------
    def _start(self, name):
        self.procs[name] = subprocess.Popen([sys.executable, '-m', 'guard.procs', *name.split(), self.folder], stdin=subprocess.PIPE)

    def _supervise(self):
        while not self.stopping:
            for name, p in list(self.procs.items()):
                if p.poll() is not None and not self.stopping:
                    self.note(f'{name} died: restarted')
                    self._start(name)
            time.sleep(.3)

    def kill(self, name):
        """Hard kill (no clean-up), as a crash would."""
        self.note(f'{name} killed on purpose')
        self.procs[name].kill()

    def _wait(self):
        for port, path in [(self.port + 1, '/view'), (self.port + 2, '/view')] + [(self.port + 10 + i, '/state') for i in range(self.n)]:
            for _ in range(200):
                try:
                    Client(port)(path)
                    break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError(f'nothing answers on port {port}')

    def close(self):
        self.stopping = True
        for p in self.procs.values():
            p.kill()
            p.wait()

    def note(self, what):
        self.notes.append(dict(at=self.clock.now(), time=hm(self.clock.now()), bank='service', state='', why=what))

    # -- calls ------------------------------------------------------------------------------------------------
    def call(self, port, path, body=None):
        c = self.local.__dict__.setdefault('c', {})
        if port not in c:
            c[port] = Client(self.port + port, timeout=30)
        return c[port](path, body)

    def add(self, rows):
        validate(rows)
        self.call(2, '/learn', [(r[0], r[2], len(TEMPLATES[r[4]]) + 1, r[1]) for r in rows])            # mock bank only
        parts = [[] for _ in range(self.n)]
        for r in rows:
            parts[shard_of(r[0], self.n)].append(r)
        got = list(self.pool.map(lambda i: self.call(10 + i, '/debits', parts[i]) if parts[i] else 0, range(self.n)))
        for g in got:
            if isinstance(g, dict):
                raise ValueError(g['error'])
        return dict(ok=True, new=sum(got))

    # -- what the AI agent may read (see checks.py) -------------------------------------------------------------
    def now(self):
        return self.clock.now()

    def ask(self, spec):
        got = list(self.readers.map(lambda i: self.call(10 + i, '/case', spec), range(self.n)))       # own threads: never in the way of /debits
        for g in got:
            if isinstance(g, dict):
                raise ValueError(g['error'])
        return got

    def log(self, bank):
        return [e for e in self.call(1, '/view')['log'] if e['bank'] == bank]

    def state(self, bank):
        """None = the guard does not answer, so nobody can say whether this bank is held."""
        try:
            return self.call(1, '/view')['banks'].get(bank, ['CLOSED'])[0]
        except OSError:
            return None

    def start_agent(self, ai):
        self.desk = Desk(self.folder, self, ai, self.note)

        def watch():
            while not self.stopping:
                time.sleep(1)
                try:
                    self.desk.look(self.call(1, '/view')['log'], self.now())
                except OSError:                                         # the guard is restarting
                    pass
        threading.Thread(target=watch, daemon=True).start()

    def stop_debit(self, d):
        return self.call(10 + shard_of(d, self.n), '/stop', d)

    def guard(self, on):
        off = os.path.join(self.folder, 'guard.off')
        if on and os.path.exists(off):
            os.remove(off)
        if not on:
            open(off, 'w').close()
        self.note('guard switched ' + ('on' if on else 'off: normal schedule'))
        return bool(on)                                                 # every worker reads the switch again within a moment

    def view(self, full=True):
        out = dict(time=hm(self.clock.now()), now=self.clock.now(), shards=[], health=None, bank=None)
        for i in range(self.n):
            try:
                out['shards'].append(self.call(10 + i, '/state', full))
            except OSError:
                out['shards'].append(None)
        for key, port in (('health', 1), ('bank', 2)):
            try:
                out[key] = self.call(port, '/view')
            except OSError:
                pass
        out['log'] = sorted(self.notes[-30:] + (out['health'] or {}).get('log', []), key=lambda e: -e['at'])[:25]
        out['cases'], out['agent'] = ([c for c in self.desk.cases if c['status'] not in ('CLOSED',)][-12:] + [c for c in self.desk.cases if c['status'] == 'CLOSED'][-4:], self.desk.on()) if self.desk else ([], False)
        return out


def page():
    with open(os.path.join(os.path.dirname(__file__), 'dashboard.html'), 'rb') as f:
        return f.read()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--folder', default=None, help='where the databases live (default: a new temporary folder)')
    ap.add_argument('--shards', type=int, default=2)
    ap.add_argument('--port', type=int, default=8400)
    ap.add_argument('--speed', type=float, default=0, help='how fast the clock runs (demo: 60)')
    ap.add_argument('--demo', action='store_true')
    a = ap.parse_args()
    folder = a.folder or tempfile.mkdtemp(prefix='attempt_guard_')
    from .sim import DAY0
    t0 = DAY0 + 4 * 3600 + 58 * 60 if a.demo else None
    s = Service(folder, a.shards, a.port, a.speed or (60.0 if a.demo else 1.0), t0)
    s.start_agent(Claude())
    kill = lambda name: s.kill(name) if name in s.procs and name != 'bank' else None
    srv = serve(a.port, {'/debits': s.add, '/stop': s.stop_debit, '/guard': s.guard, '/view': lambda _: s.view(), '/agent': s.desk.switch, '/approve': s.desk.approve,
                         '/reject': lambda b: s.desk.reject(*b), '/reply': lambda b: s.desk.reply(*b), '/done': s.desk.done, '/kill': kill,
                         '/outage': lambda b: (s.note(f"test: {', '.join(b['banks'])} " + ('works again' if not b['hours'] else f"now fails for {b['only']} only" if b.get('only') else 'goes down')),
                                               s.call(2, '/outage', b))[1]}, {'/': page})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f'Attempt Guard is running: http://127.0.0.1:{a.port}   (data in {folder}; Ctrl+C stops it)', flush=True)
    if a.demo:
        from .rail import make_debits
        s.add(make_debits(3000, DAY0, ('05:00', '09:00')))
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        s.close()


if __name__ == '__main__':
    main()

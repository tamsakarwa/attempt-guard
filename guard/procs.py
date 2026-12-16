"""The service's processes. Each can be killed and restarted alone.

  gateway  takes debits in, sends each to its shard, shows the dashboard, restarts dead processes
  worker   one per shard, owns one database file: the only place where attempts are decided and recorded
  health   bank breakers, shared by all workers (may die: workers then follow the normal schedule)
  bank     stand-in for the bank side, with its own books

    python -m guard.procs worker 0 <folder>      (normally started by guard.gateway)
"""
import json
import os
import queue
import sys
import threading
import time
from zlib import crc32

from .checks import on_shard
from .health import BankHealth
from .net import Client, Clock, serve
from .policy import Config
from .rail import Rail
from .shard import Shard


def load(folder):
    r = json.load(open(os.path.join(folder, 'run.json'), encoding='utf-8'))
    cfg = {k: tuple(v) if isinstance(v, list) else v for k, v in r['cfg'].items()}
    cfg['snapshot_ttl_s'] = cfg.get('snapshot_ttl_s', Config.snapshot_ttl_s) * r['speed']      # five real seconds
    return r, Clock(r['t0'], r['wall0'], r['speed']), Config(**cfg)


def shard_of(debit_id, n):
    return crc32(debit_id.encode()) % n


class BankClient:
    def __init__(self, port):
        self.call = Client(port)

    def send(self, refs, now):
        try:
            self.call('/send', refs)
        except OSError:
            pass                                                        # unknown whether it arrived: status check decides

    def status(self, refs, now):
        try:
            return [tuple(a) for a in self.call('/status', refs)]
        except OSError:
            return [None] * len(refs)


def worker(i, folder):
    run, clock, cfg = load(folder)
    port = run['port']
    shard = Shard(os.path.join(folder, f'shard{i}.db'), BankClient(port + 2), cfg, shards=run['shards'], exclusive=True, wait=15,
                  clock=clock.now)
    inbox, off = queue.Queue(), os.path.join(folder, 'guard.off')       # the kill switch survives a restart
    shard.guard = not os.path.exists(off)

    def ask(kind):
        def fn(body):
            done = threading.Event()
            box = []
            inbox.put((kind, body, box, done))
            if not done.wait(20) or not box:
                raise OSError('shard busy')
            return box[0]
        return fn
    srv = serve(port + 10 + i, {'/debits': ask('debits'), '/stop': ask('stop'), '/state': ask('state'), '/case': ask('case'), '/guard': ask('guard')})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    bank, guard, ack = Client(port + 2), Client(port + 1, timeout=.5), ['', 0]
    pending, parcel, next_health = [], None, 0.0
    while True:
        wall, busy = time.perf_counter(), 0
        while True:                                                     # requests: answered only after the commit
            try:
                kind, body, box, done = inbox.get_nowait()
            except queue.Empty:
                break
            if kind == 'debits':
                try:
                    box.append(shard.add(body))
                except Exception as e:                                  # one bad request must not stop this worker
                    box.append(dict(error=str(e)))
            elif kind == 'stop':
                box.append(shard.stop(body))
            elif kind == 'case':
                try:
                    box.append(on_shard(shard.db, body))
                except Exception as e:
                    box.append(dict(error=str(e)))
            elif kind == 'guard':
                shard.guard = not os.path.exists(off)
                box.append(shard.guard)
            else:
                box.append(dict(shard=i, stats=dict(shard.stats), waiting=dict(shard.n_ready), guard=shard.guard, pid=os.getpid(),
                                states=shard.counts() if body else None, people=shard.people() if body else None,
                                fresh=clock.now() - shard.snap_at <= cfg.snapshot_ttl_s))
            done.set()
            busy += 1
        try:                                                            # results: taken off the bank's queue only after our commit
            ack, events = bank('/events', [i, *ack])
        except OSError:
            events = []
        now = clock.now()
        if wall >= next_health:
            shard.guard = not os.path.exists(off)
            pending = (pending + shard.take_health())[-20_000:]         # health figures may be lost; debits may not
            if parcel is None:                                          # a parcel keeps its number until the guard confirms it, so a
                parcel, pending = [i, time.time_ns(), pending], []      # repeated call is not counted twice
            try:
                shard.set_health({k: tuple(v) for k, v in guard('/health', parcel).items()}, now)
                parcel, next_health = None, wall + .2
            except OSError:
                next_health = wall + 2                                  # dead or hung: do not let it slow the payments down
        sent = shard.tick(now, [tuple(e) for e in events])
        if not (events or sent or busy):
            time.sleep(.005)


def health(folder):
    run, clock, cfg = load(folder)
    h, lock, seen = BankHealth(cfg), threading.Lock(), {}
    path, kept = os.path.join(folder, 'paused_banks.json'), {}
    try:
        h.restore(json.load(open(path, encoding='utf-8')), clock.now())     # a crash in the middle of an outage must not forget it
    except FileNotFoundError:
        pass
    except Exception as e:                                              # damaged file: start empty
        print('no saved pauses:', e, file=sys.stderr)

    def report(parcel):
        who, number, rows = parcel
        with lock:
            now = clock.now()
            if seen.get(who) != number:
                h.report(rows)
                seen[who] = number
            h.update(now)
            if h.save() != kept.get('last'):
                try:
                    state = h.save()
                    with open(path + '.new', 'w', encoding='utf-8') as f:
                        json.dump(state, f)
                    os.replace(path + '.new', path)
                    kept['last'] = state
                except OSError:                                         # file in use: try again at the next report
                    pass
            return h.snapshot(now)

    def view(_):
        with lock:
            return dict(log=h.log[-60:], banks={b: (r.state, sum(v[0] for v in r.counts.values()), sum(v[1] for v in r.counts.values()))
                                               for b, r in h.b.items()}, pid=os.getpid())
    serve(run['port'] + 1, {'/health': report, '/view': view}).serve_forever()


def bank(folder):
    """The mock bank. Its books live in its own memory: they survive any restart of our service, not of itself."""
    run, clock, _ = load(folder)
    rail, lock = Rail(seed=run['seed'], lose=run['lose'], dup=run['dup']), threading.Lock()
    n = run['shards']
    boot = str(time.time_ns())                                          # tells workers that the event numbers started again
    boxes, first, caps = [[] for _ in range(n)], [0] * n, {}

    def learn(rows):
        with lock:
            for d, b, cap, mer in rows:
                rail.bank_of.setdefault(d, b)
                rail.merchant_of[d] = mer
                caps[d] = cap
        return len(rows)

    def send(refs):
        with lock:
            rail.send([tuple(r) for r in refs], clock.now())
        return len(refs)

    def status(refs):
        with lock:
            return rail.status(refs, clock.now())

    def events(body):
        i, seen_boot, ack = body
        ack = ack if seen_boot == boot else 0
        with lock:
            for e in rail.events(clock.now()):
                boxes[shard_of(e[1], n)].append(e)
            drop = max(0, ack - first[i])
            del boxes[i][:drop]
            first[i] += drop
            out = boxes[i][:2000]
            return [boot, first[i] + len(out)], out

    def outage(body):
        with lock:
            now = clock.now()
            for b in body['banks']:
                spans = [s for s in rail.out.get(b, []) if s[1] <= now]
                rail.out[b] = spans + ([(now, now + body['hours'] * 3600)] if body['hours'] else [])
            rail.mode = body.get('mode', 'decline')
            rail.share, rail.only = body.get('share', 1.0), body.get('only') or {}
        return True

    def view(_):
        with lock:
            now = clock.now()
            hit = sum(1 for v in rail.book.values() if v[4])
            return dict(attempts=len(rail.book), paid=sum(1 for v in rail.paid.values() if v), on_down_bank=hit,
                        down=[b for b in rail.out if rail.down(b, now)],
                        violations=rail.violations(caps))

    def ledger(path):
        with lock, open(path, 'w', encoding='utf-8') as f:
            for (d, k), v in rail.book.items():
                f.write(f'{d},{k},{v[0]:.4f},{v[2]},{int(v[4])}\n')
            return len(rail.book)
    serve(run['port'] + 2, {'/learn': learn, '/send': send, '/status': status, '/events': events, '/outage': outage, '/view': view,
                            '/ledger': ledger}).serve_forever()


def follow_parent():
    """Stop when the gateway is gone, so no orphan keeps a database open."""
    sys.stdin.buffer.read()
    os._exit(0)


if __name__ == '__main__':
    what, *rest = sys.argv[1:]
    threading.Thread(target=follow_parent, daemon=True).start()
    if what == 'worker':
        worker(int(rest[0]), rest[1])
    else:
        dict(health=health, bank=bank)[what](rest[0])

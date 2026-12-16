"""A simulated day for testing the agent: the real shard, guard and checks. Only the clock and the bank are simulated."""
from .checks import on_shard
from .health import BankHealth
from .policy import Config, at, hm
from .rail import Rail, make_debits
from .shard import Shard
from .sim import DAY0


class World:
    def __init__(self, outages, n=8000, seed=1, batch=('05:00', '09:00'), template='hourly', **kw):
        """outages: {bank: [(from, to)]} with HH:MM times. kw: mode, share, only (see rail.Rail)."""
        self.rail = Rail({b: [(at(DAY0, x), at(DAY0, y)) for x, y in v] for b, v in outages.items()}, seed=seed, **kw)
        self.cfg, self.t = Config(), at(DAY0, '05:00')
        self.shard, self.health = Shard(':memory:', self.rail, self.cfg, durable=False), BankHealth(self.cfg)
        self.shard.add(make_debits(n, DAY0, batch, template, seed=seed, rail=self.rail))

    def run_to(self, hhmm='23:00', until=None):
        """Until a time, or until a condition is true. Returns the time."""
        end = at(DAY0, hhmm)
        while self.t < end:
            self.t += 5
            self.health.report(self.shard.take_health())
            self.health.update(self.t)
            self.shard.set_health(self.health.snapshot(self.t), self.t)
            self.shard.tick(self.t, self.rail.events(self.t))
            if until and until(self):
                break
        return hm(self.t)

    # what the agent may use
    def now(self):
        return self.t

    def ask(self, spec):
        return [on_shard(self.shard.db, spec)]

    def log(self, bank):
        return [e for e in self.health.log if e['bank'] == bank]

    def state(self, bank):
        return self.health.b[bank].state if bank in self.health.b else 'CLOSED'

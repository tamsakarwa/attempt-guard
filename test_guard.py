"""Rules the guard service must never break, checked against the mock bank's own books.

    python -m unittest test_guard -v
"""
import contextlib
import io
import json
import os
import random
import sqlite3
import tempfile
import unittest

from guard import backtest
from guard.health import BankHealth
from guard.incident import write_up
from guard.net import Client
from guard.policy import DAY, TEMPLATES, Config, at, back, hold_limit, in_peak, next_free
from guard.rail import Rail, make_debits
from guard.shard import Shard
from guard.sim import DAY0, day

TERMINAL = {'SUCCEEDED', 'EXHAUSTED', 'STOPPED', 'REVIEW', 'EXPIRED'}


class Crash(Exception):
    pass


class CrashyRail:
    """Stops the program before, in the middle of, or just after handing attempts to the bank."""
    def __init__(self, rail, rng, p):
        self.rail, self.rng, self.p = rail, rng, p

    def send(self, refs, now):
        x = self.rng.random()
        if x < self.p:
            self.rail.send(refs[:self.rng.choice([0, len(refs) // 2, len(refs)])], now)
            raise Crash
        self.rail.send(refs, now)

    def status(self, refs, now):
        return self.rail.status(refs, now)


def random_day(seed, folder):
    rng = random.Random(seed)
    cfg = Config(hold_days=rng.choice([1, 1, 2]), bank_rate=rng.choice([.5, 2, 5]))
    tpl, guard = rng.choice(list(TEMPLATES)), rng.random() < .8
    banks = rng.sample(['SBI', 'HDFC', 'PNB', 'Canara', 'Bank 11', 'Bank 12'], 3)
    out = {b: [(s := DAY0 + rng.uniform(0, 20) * 3600, s + rng.uniform(.1, 14) * 3600) for _ in range(rng.choice([1, 1, 3]))] for b in banks}
    rail = Rail(out, seed=seed, mode=rng.choice(['decline', 'timeout']), share=rng.choice([1, 1, .6, .4]),
                lose=rng.choice([0, .05, .2]), dup=rng.choice([0, .2]), latency=rng.choice([(1, 4), (1, 4), (60, 900)]))
    rows = make_debits(300, DAY0, (f'{rng.randrange(0, 12):02d}:00', f'{rng.randrange(13, 23):02d}:00'), tpl, seed=seed, rail=rail)
    crashy = CrashyRail(rail, rng, rng.choice([0, .02, .1]))
    path = os.path.join(folder, f'{seed}.db')
    new = lambda: Shard(path, crashy, cfg, guard=guard, durable=False)
    shard, health, crashes, pending = new(), BankHealth(cfg), 0, []
    shard.add(rows)
    shard.add(rows)                                                      # the same batch twice must change nothing
    stopped = {r[0] for r in rng.sample(rows, 10)}
    t, dead_until, asked, open_then = DAY0, 0, {}, set()
    while t < DAY0 + DAY * (cfg.hold_days + 1):
        pending += rail.events(t)
        rng.shuffle(pending)                                             # any order
        if rng.random() < .002:
            dead_until = t + rng.uniform(60, 7200)                       # bank-health process dies and comes back empty
            health = BankHealth(cfg)
        try:
            if t >= dead_until:
                health.report(shard.take_health())
                health.update(t)
                shard.set_health(health.snapshot(t), t)
            if stopped and t > DAY0 + 6 * 3600:
                for d in stopped:
                    shard.stop(d)
                    asked[d] = t
                    open_then |= set(shard.db.execute('SELECT debit_id, n FROM attempts WHERE debit_id=?', (d,)).fetchall())
                stopped = set()
            batch = pending[:]
            shard.tick(t, batch)
            pending = []
        except Crash:
            crashes += 1
            pending = batch if rng.random() < .5 else []                 # results delivered again, or lost for good
            shard.db.close()
            shard = new()
        t += 20
    return rows, rail, shard, crashes, asked, open_then


class Invariants(unittest.TestCase):
    def test_random_days(self):
        crashes = attempts = 0
        with tempfile.TemporaryDirectory() as folder:
            for seed in range(int(os.environ.get('GUARD_DAYS', 60))):
                with self.subTest(seed=seed):
                    rows, rail, shard, c, asked, open_then = random_day(seed, folder)
                    noted = {r[0] for r in shard.db.execute('SELECT debit_id FROM incidents')}
                    crashes, attempts = crashes + c, attempts + len(rail.book)
                    v = rail.violations({r[0]: len(TEMPLATES[r[4]]) + 1 for r in rows})
                    self.assertEqual(sum(v.values()), 0, v)
                    states = dict(shard.db.execute('SELECT id, state FROM debits').fetchall())
                    self.assertEqual(len(states), len(rows))                       # none lost
                    self.assertEqual(set(states.values()) - TERMINAL, set())       # none forgotten
                    for d, s in states.items():
                        if s == 'SUCCEEDED':
                            self.assertEqual(rail.paid[d], 1)                      # 'paid' only if the bank says so
                        elif s in ('EXHAUSTED', 'STOPPED'):
                            self.assertEqual(rail.paid[d], 0)                      # a real payment is never missed
                        if s not in ('STOPPED', 'EXPIRED'):
                            self.assertGreater(rail.arrivals[d] + (d in noted), 0)  # never reached the bank = a person is told
                    late = max(v[0] for v in rail.book.values()) - (DAY0 + DAY * shard.cfg.hold_days)
                    self.assertLess(late, shard.cfg.late_s + 60)
                    for (d, n), v in rail.book.items():                            # nothing new after a stop request
                        self.assertFalse(d in asked and v[0] >= asked[d] and (d, n) not in open_then, d)
                    shard.db.close()
        self.assertGreater(crashes, int(os.environ.get('GUARD_DAYS', 60)))
        print(f'\n  {attempts:,} attempts checked, {crashes} crashes')


class Database(unittest.TestCase):
    def setUp(self):
        self.rail = Rail(lose=0, dup=0)
        self.rail.bank_of['d'] = 'SBI'
        self.s = Shard(':memory:', self.rail, guard=False, durable=False)
        self.t = at(DAY0, '05:00')
        self.s.add([('d', 'M1', 'SBI', 100, 'hourly', self.t)])

    def state(self):
        return self.s.db.execute("SELECT state FROM debits WHERE id='d'").fetchone()[0]

    def test_database_refuses_a_second_open_attempt(self):
        self.s.tick(self.t)
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.db.execute("INSERT INTO attempts(debit_id,n,state,sent_at) VALUES('d',2,'PENDING',0)")

    def test_database_refuses_a_fifth_attempt(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.db.execute("INSERT INTO attempts(debit_id,n,state,sent_at) VALUES('d',5,'TECH',0)")

    def test_low_balance_tells_the_guard_that_the_bank_works(self):
        self.s.tick(self.t)
        self.s.results([('e1', 'd', 1, 'BUSINESS', 'insufficient_funds')], self.t + 5)
        self.assertEqual([h[2] for h in self.s.take_health()], ['UP'])

    def test_paid_after_reported_failure_cancels_the_retry(self):
        self.s.tick(self.t)
        self.s.results([('e1', 'd', 1, 'TECH', '')], self.t + 5)
        self.assertEqual(self.state(), 'SCHEDULED')
        self.s.results([('e2', 'd', 1, 'SUCCESS', '')], self.t + 60)
        self.assertEqual(self.state(), 'SUCCEEDED')
        self.s.tick(self.t + 4000)
        self.assertEqual(self.rail.arrivals['d'], 1)

    def test_two_successes_raise_a_refund_incident(self):
        self.s.tick(self.t)
        self.s.results([('e1', 'd', 1, 'TECH', '')], self.t + 5)
        self.s.tick(self.t + 3700)
        self.s.results([('e2', 'd', 1, 'SUCCESS', ''), ('e3', 'd', 2, 'SUCCESS', '')], self.t + 3800)
        self.assertEqual(self.rail.arrivals['d'], 2)
        what = [r[0] for r in self.s.db.execute('SELECT what FROM incidents')]
        self.assertTrue(any('refund' in w for w in what))

    def test_second_worker_cannot_open_the_same_shard(self):
        with tempfile.TemporaryDirectory() as f:
            a = Shard(os.path.join(f, 'x.db'), self.rail, exclusive=True)
            with self.assertRaises(sqlite3.OperationalError):
                Shard(os.path.join(f, 'x.db'), self.rail, exclusive=True, wait=.2)
            a.db.close()


class Found(unittest.TestCase):
    """One test per bug found by the code review of 16 Dec 2026."""

    def setUp(self):
        self.rail, self.t = Rail(lose=0, dup=0), at(DAY0, '05:00')
        self.s = Shard(':memory:', self.rail, guard=True, durable=False)

    def add(self, *rows):
        for i, mer, tpl, t in rows:
            self.rail.bank_of[i] = 'B'
            self.s.add([(i, mer, 'B', 100, tpl, t)])

    def state(self, d='d'):
        return self.s.db.execute('SELECT state FROM debits WHERE id=?', (d,)).fetchone()[0]

    def test_dead_peer_is_an_oserror(self):
        with self.assertRaises(OSError):
            Client(8999, timeout=2)('/x')

    def two_open(self):
        self.add(('d', 'M', '3-hourly', self.t))
        self.s.tick(self.t)
        self.s.results([('a', 'd', 1, 'TECH', '')], self.t + 5)
        self.s.future = [(self.t + 60, 'd')]
        self.rail.send = lambda refs, now: None                              # attempt 2 is recorded but never reaches the bank
        self.s.tick(self.t + 60)
        self.s.results([('b', 'd', 1, 'SUCCESS', '')], self.t + 70)
        self.assertEqual(self.state(), 'SUCCEEDED')

    def test_unknown_second_attempt_does_not_reopen_a_paid_debit(self):
        self.two_open()
        self.rail.status = lambda refs, now: [('PENDING', '')] * len(refs)
        for k in range(1, 200):
            self.s.check_status(self.t + k * 60)
        self.s.results([('c', 'd', 2, 'TECH', '')], self.t + 12_100)
        self.assertEqual(self.state(), 'SUCCEEDED')

    def test_paid_debit_is_not_sent_again_after_a_crash(self):
        self.two_open()
        sent = []
        self.rail.send = lambda refs, now: sent.extend(refs)
        for k in range(1, 300):
            self.s.tick(self.t + k * 60)
        self.assertEqual(sent, [])
        self.assertEqual(self.state(), 'SUCCEEDED')

    def test_stop_while_in_flight(self):
        self.add(('d', 'M', 'hourly', self.t))
        self.s.tick(self.t)
        self.assertEqual(self.s.stop('d'), 'STOPS_AFTER_OPEN_ATTEMPT')
        self.s.results([('a', 'd', 1, 'TECH', '')], self.t + 5)
        self.assertEqual(self.state(), 'STOPPED')

    def test_crash_just_before_peak_is_sent_after_it(self):
        t, sent = at(DAY0, '09:50'), []
        self.add(('d', 'M', 'hourly', t))
        real, self.rail.send = self.rail.send, lambda refs, now: None
        self.s.tick(t)
        self.rail.send = lambda refs, now: (sent.append(now), real(refs, now))
        for k in range(1, 300):
            self.s.tick(t + k * 60)
        self.assertEqual(len([x for x in sent if x < at(DAY0, '13:05')]), 1)
        self.assertFalse(any(in_peak(x) for x in sent))

    def test_short_status_reply_loses_nobody(self):
        self.add(*[(f'd{i}', 'M', 'hourly', self.t) for i in range(5)])
        self.s.tick(self.t)
        self.rail.status = lambda refs, now: []
        for k in range(1, 150):
            self.s.check_status(self.t + k * 60)
        self.assertEqual({self.state(f'd{i}') for i in range(5)}, {'IN_FLIGHT'})
        del self.rail.status                                                 # the status service works again
        self.s.check_status(self.t + 9100)
        self.assertNotIn('IN_FLIGHT', self.s.counts())

    def test_bad_rows_are_refused_and_leave_nothing_open(self):
        good = ['x', 'M', 'B', 100, 'hourly', self.t]
        for k, v in ((3, 2 ** 63), (3, 0), (3, True), (0, chr(0xd800)), (1, ''), (4, 'weekly'), (5, float('nan')), (5, None)):
            bad = good[:]
            bad[k] = v
            with self.assertRaises(ValueError):
                self.s.add([tuple(good), tuple(bad)])
        self.assertEqual(self.s.counts(), {})
        self.s.tick(self.t)

    def test_hold_limit_releases_only_debits_that_reached_it(self):
        self.add(*[(f'a{i}', 'M1', '3-hourly', self.t) for i in range(100)], *[(f'b{i}', 'M2', 'hourly', self.t) for i in range(100)])
        for k in range(5 * 3600 // 5):
            now = self.t + k * 5
            self.s.set_health({'B': ('OPEN', 0.0, 0)}, now)
            self.s.tick(now)
        self.assertEqual({d[0] for d in self.rail.arrivals}, {'a'})
        self.assertEqual(len(self.rail.arrivals), 100)

    def test_slow_answer_is_counted_once(self):
        self.add(*[(f'd{i}', 'M', 'hourly', self.t) for i in range(3)])
        self.rail.status = lambda refs, now: [('PENDING', '')] * len(refs)
        self.s.tick(self.t)
        self.s.check_status(self.t + 121)
        self.s.results([(f'e{i}', f'd{i}', 1, 'TECH', '') for i in range(3)], self.t + 180)
        h = BankHealth()
        h.report(self.s.take_health())
        self.assertEqual(h._tally(h.b['B'], 0), (3, 3))

    def test_probe_ids_do_not_repeat_after_a_restart(self):
        ids = []
        for start in (self.t, self.t + 5000):
            h = BankHealth()
            h.report([('B', start, 'TECH', 30)])
            h.update(start + 1)
            h.update(start + 902)
            ids.append(h.b['B'].probe_id)
        self.assertNotEqual(*ids)

    def test_slow_restart_with_failures_pauses_again(self):
        h = BankHealth()
        h.b['B'].state, h.b['B'].since = 'RAMP', self.t
        h.report([('B', self.t + 5, 'TECH', 9)])
        h.update(self.t + 300)
        self.assertEqual(h.b['B'].state, 'OPEN')

    def test_speed_limit_is_the_stated_one(self):
        self.add(*[(f'd{i}', f'M{i % 3}', 'hourly', self.t) for i in range(3000)])
        for step in (1, 5, 20):
            a, t0 = len(self.rail.book), self.t + step * 300
            for k in range(200 // step):
                self.s.gap = step
                self.s.send(t0 + k * step)
            self.assertAlmostEqual((len(self.rail.book) - a) / 200, 5, delta=.8)

    def test_clock_going_back_does_not_freeze_debits(self):
        self.add(('d', 'M', 'hourly', self.t))
        self.s.set_health({'B': ('OPEN', 0.0, 0)}, self.t + 3600)
        self.assertEqual(self.s.tick(self.t), 1)

    def test_same_id_with_new_details_is_reported(self):
        self.add(('d', 'M', 'hourly', self.t))
        self.s.add([('d', 'M', 'B', 100, 'hourly', self.t + 30 * DAY)])
        self.assertEqual(self.s.stats['incidents'], 1)

    def test_backtest_says_no_without_an_outage(self):
        rows = [(self.t + i, 'B', f'd{i}', 'TECH' if i % 1000 == 0 else 'BUSINESS', 100, 'M', 1) for i in range(10_000)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(backtest.show(backtest.report(rows, backtest.run(rows))))


class FoundAgain(Found):
    """Second code review, 16 Dec 2026."""
    T = at(DAY0, '05:00')

    def health(self, *rows, step=1):
        """rows: (second, kind, count, merchant, attempt). Returns the second at which the bank was paused, or None."""
        h = BankHealth()
        for s in range(0, 4000, step):
            h.report([('B', self.T + r[0], r[1], r[2], r[3], r[4]) for r in rows if s <= r[0] < s + step])
            h.update(self.T + s + step)
            if h.b['B'].state == 'OPEN':
                return s, h
        return None, h

    def test_good_answers_before_an_outage_do_not_hide_it(self):
        rows = [(i, 'UP', 1, 'M2', 1) for i in range(20)] + [(100 + i, 'TECH', 1, 'M1', 1) for i in range(400)]
        self.assertLess(self.health(*rows)[0], 190)

    def test_outage_during_a_retry_only_hour_still_pauses(self):
        rows = [(i, 'UP', 1, f'M{i % 5}', 1) for i in range(300)] + [(400 + i, 'TECH', 1, f'M{i % 5}', 2) for i in range(800)]
        self.assertLess(self.health(*rows)[0], 750)

    def test_second_and_third_attempts_failing_is_still_only_retries(self):
        rows = [(i, 'UP', 1, f'M{i % 5}', 1) for i in range(600)] + [(i, 'TECH', 1, f'M{i % 5}', 2 + i % 2) for i in range(600)] * 2
        at_s, h = self.health(*rows)
        self.assertIsNone(at_s)
        self.assertIn('only attempts retries', h.log[0]['why'])

    def test_one_broken_merchant_does_not_stop_a_restart(self):
        h = BankHealth()
        h.b['B'].state, h.b['B'].since = 'RAMP', self.T
        h.report([('B', self.T + 5, 'TECH', 40, 'M3', 1), ('B', self.T + 5, 'UP', 60, 'M1', 1)])
        h.update(self.T + 10)
        self.assertEqual(h.b['B'].state, 'RAMP')
        h.update(self.T + 300)
        self.assertEqual(h.b['B'].state, 'CLOSED')

    def test_small_broken_merchant_raises_an_alert(self):
        rows = [(i, 'UP', 10, 'M1', 1) for i in range(100)] + [(i, 'TECH', 1, 'M9', 1) for i in range(100)]
        _, h = self.health(*rows)
        self.assertTrue(any('M9' in e['why'] for e in h.log))

    def test_service_down_all_night_does_not_send_yesterdays_debits(self):
        self.add(('a', 'M', 'hourly', self.t), ('b', 'M', 'hourly', self.t + 7200))
        real, self.rail.send = self.rail.send, lambda refs, now: None
        self.s.tick(self.t)                                                  # 'a' is recorded, then the program stops before sending
        self.rail.send = real
        for k in range(60):
            self.s.tick(at(DAY0 + DAY, '13:30') + k * 120)
        self.assertEqual(dict(self.rail.arrivals), {})
        self.assertEqual((self.state('a'), self.state('b')), ('EXPIRED', 'EXPIRED'))
        self.assertEqual(self.s.people()['count'], 2)

    def test_resends_respect_the_speed_limit_and_the_pause(self):
        t = at(DAY0, '09:50')
        self.s.cfg = Config(bank_rate=100)
        self.add(*[(f'd{i}', 'M', 'hourly', t - 600) for i in range(600)])
        real, self.rail.send = self.rail.send, lambda refs, now: None
        for k in range(20):
            self.s.tick(t + k)
        self.rail.send, self.s.cfg = real, Config()
        t = at(DAY0, '13:00')
        for k in range(60):
            self.s.set_health({'B': ('OPEN', 0.0, 0)}, t + k)
            self.s.tick(t + k)
        self.assertEqual(len(self.rail.book), 0)
        for k in range(60, 120):
            self.s.set_health({}, t + k)
            self.s.tick(t + k)
        self.assertLess(len(self.rail.book), 330)
        self.assertGreater(len(self.rail.book), 250)

    def test_our_own_status_service_failing_is_not_a_bank_outage(self):
        self.add(*[(f'd{i}', 'M', 'hourly', self.t) for i in range(30)])
        for k in range(10):
            self.s.tick(self.t + k)
        self.rail.status = lambda refs, now: [None] * len(refs)
        self.s.take_health()
        for k in range(1, 100):
            self.s.check_status(self.t + k * 60)
        self.assertEqual(self.s.take_health(), [])
        self.assertEqual(self.s.counts(), {'IN_FLIGHT': 30})

    def test_restarting_slowly_does_not_make_debits_miss_their_limit(self):
        self.add(*[(f'd{i}', f'M{i % 4}', 'hourly', self.t) for i in range(900)])
        t = at(DAY0, '21:30')
        for k in range(900):
            self.s.set_health({'B': ('RAMP', .05, 0)}, t + k)
            self.s.tick(t + k)
        self.assertEqual(len(self.rail.arrivals), 900)

    def test_many_waiting_merchants_and_limits_all_leave_in_time(self):
        rows = [(f'd{i}', f'M{i % 7}', 'hourly', self.t + i % 3600) for i in range(2100)]
        self.add(*rows)
        t = self.t
        while t < at(DAY0, '23:59'):
            self.s.set_health({'B': ('OPEN', 0.0, 0)}, t)
            self.s.tick(t, [(f'{d}:{n}', d, n, 'TECH', '') for d, n, *_ in
                            [(e[2][1], e[2][2]) for e in self.rail.box if e[0] <= t]])
            self.rail.box = [e for e in self.rail.box if e[0] > t]
            t += 5
        self.assertEqual({v for v in self.rail.arrivals.values()}, {3})          # every debit still got all three attempts

    def test_pilot_holds_only_its_own_half(self):
        self.s.cfg = Config(pilot_share=.5, pilot_banks=('B',), bank_rate=50)
        self.add(*[(f'd{i}', 'M', 'hourly', self.t) for i in range(400)])
        for k in range(300):
            self.s.set_health({'B': ('OPEN', 0.0, 0)}, self.t + k)
            self.s.tick(self.t + k)
        self.assertTrue(160 < len(self.rail.arrivals) < 240)

    def test_resend_takes_the_suspicion_back_at_the_old_time(self):
        self.add(('d', 'M', 'hourly', self.t))
        self.rail.send = lambda refs, now: None
        self.s.tick(self.t)
        self.rail.status = lambda refs, now: [('PENDING', '')] * len(refs)
        self.s.tick(self.t + 121)
        self.rail.status = lambda refs, now: [('NOT_FOUND', '')] * len(refs)
        self.s.tick(self.t + 901)
        self.s.results([('e', 'd', 1, 'TECH', '')], self.t + 910)
        h = BankHealth()
        h.report(self.s.take_health())
        self.assertEqual(h._tally(h.b['B'], 0), (1, 1))

    def test_backtest_does_not_count_a_broken_merchant_as_a_bank_outage(self):
        rows = [(self.T + i, 'B', f'd{i}', 'TECH' if i % 5 < 3 else 'BUSINESS', 100, 'M3' if i % 5 < 3 else 'M1', 1) for i in range(9000)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(backtest.show(backtest.report(rows, backtest.run(rows))))

    def history(self, down_until):
        """Hourly schedule, bank down from 05:00, then normal answers until the evening."""
        rows, end = [], at(DAY0, down_until)
        for i in range(600):
            for n in range(3):
                t = self.T + i * 5 + n * 3600
                rows.append((t, 'B', f'a{i}', 'TECH' if t < end else 'BUSINESS', 100, f'M{i % 4}', n + 1))
        for i in range(2000):
            t = at(DAY0, '13:00') + i * 5 if i < 1000 else at(DAY0, '21:30') + i
            rows.append((t, 'B', f'b{i}', 'TECH' if t < end else 'BUSINESS', 100, f'M{i % 4}', 1))
        return sorted(rows)

    def test_backtest_prefers_the_cheaper_answer(self):
        rows = self.history('09:30')
        r = backtest.report(rows, backtest.run(rows))
        self.assertEqual((r['recoverable'], r['cheaper']), (600, 600))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(backtest.show(r))

    def test_backtest_says_yes_when_only_the_guard_could_help(self):
        rows = self.history('17:00')
        r = backtest.report(rows, backtest.run(rows))
        self.assertGreater(r['recoverable'] - r['cheaper'], 500)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(backtest.show(r))

    def test_guard_restart_remembers_a_paused_bank(self):
        h = BankHealth()
        h.report([('B', self.T, 'TECH', 30, 'M1', 1), ('B', self.T, 'TECH', 30, 'M2', 1)])
        h.update(self.T + 1)
        new = BankHealth()
        new.restore(json.loads(json.dumps(h.save())), self.T + 60)
        self.assertEqual(new.snapshot(self.T + 60)['B'][0], 'OPEN')
        new.update(self.T + 902)
        self.assertGreater(new.b['B'].probe_id, 0)
        old = BankHealth()
        old.restore(h.save(), self.T + DAY)                                  # yesterday's outage is not today's
        self.assertEqual(old.snapshot(self.T + DAY), {})

    def test_guard_restart_in_peak_hours_remembers_too(self):
        h, t = BankHealth(), at(DAY0, '08:00')
        for s in range(0, 2 * 3600, 20):
            h.report([('B', t + s, 'TECH', 2, f'M{s % 3}', 1)])
            h.update(t + s + 1)
        for when in ('10:30', '11:45', '12:55'):
            h.update(at(DAY0, when))
            new = BankHealth()
            new.restore(h.save(), at(DAY0, when))
            self.assertEqual(new.snapshot(at(DAY0, when))['B'][0], 'OPEN', when)

    def test_resent_attempt_gets_all_its_status_checks(self):
        self.add(('d', 'M', 'hourly', self.t))
        self.rail.send = lambda refs, now: None
        self.s.tick(self.t)
        asked = []
        self.rail.status = lambda refs, now: asked.append(now - self.t) or [('NOT_FOUND', '') if now < self.t + 1000 else ('PENDING', '')] * len(refs)
        for k in range(10, 5000, 10):
            self.s.tick(self.t + k)
        self.assertEqual(self.s.counts(), {'IN_FLIGHT': 1})
        self.assertEqual(asked, [120, 900, 1020, 1800])

    def test_worker_restart_does_not_repeat_a_test_batch(self):
        with tempfile.TemporaryDirectory() as f:
            new = lambda: Shard(os.path.join(f, 'x.db'), self.rail, durable=False)
            s = new()
            s.add([(f'd{i}', 'M', 'B', 100, 'hourly', self.t) for i in range(200)])
            self.rail.bank_of.update({f'd{i}': 'B' for i in range(200)})
            s.set_health({'B': ('OPEN', 0.0, 0)}, self.t)
            s.tick(self.t)
            for pid in (1, 1, 1, 1):
                s.set_health({'B': ('OPEN', 0.0, pid)}, self.t + 900)
                s.tick(self.t + 900)
                s.db.close()
                s = new()
            s.db.close()
        self.assertTrue(0 < len(self.rail.arrivals) <= 10)

    def test_backtest_cheaper_schedule_must_meet_a_working_bank(self):
        rows, down = [], lambda t: at(DAY0, '05:00') <= t < at(DAY0, '07:55') or at(DAY0, '08:30') <= t < at(DAY0, '16:50')
        put = lambda t, d, m, n: rows.append((t, 'B', d, 'TECH' if down(t) else 'BUSINESS', 100, m, n))
        for i, t in enumerate(range(int(at(DAY0, '05:00')), int(at(DAY0, '10:00')), 20)):
            put(t, f'n{i}', f'M{i % 4}', 1)
        for i, t in enumerate(range(int(at(DAY0, '13:00')), int(at(DAY0, '17:00')), 20)):
            put(t, f'o{i}', f'M{i % 4}', 1)
        for i in range(40):
            for n in range(3):
                put(at(DAY0, '05:40') + i + n * 3600, f'x{i}', f'M{i % 4}', n + 1)
        rows.sort()
        r = backtest.report(rows, backtest.run(rows))
        self.assertGreaterEqual(r['recoverable'] - r['cheaper'], 40)

    def test_backtest_one_lucky_answer_is_not_a_recovery(self):
        rows = [(self.T + i, 'B', f'd{i}', 'BUSINESS' if i % 33 == 0 else 'TECH', 100, f'M{i % 4}', 1) for i in range(9000)]
        self.assertEqual(backtest.report(rows, backtest.run(rows))['recoverable'], 0)


for _name in [n for n in vars(Found) if n.startswith('test_')]:            # run the first review's tests once only
    setattr(FoundAgain, _name, None)


class WriteUp(unittest.TestCase):
    """The AI draft is checked by code before a person sees it as ready."""
    FACTS = dict(by_merchant={'merchant M1': '1 of 20 failed technically', 'merchant M3': '30 of 30 failed technically'}, bank='SBI',
                 time_window='06:00 to 06:45 IST', this_bank='31 of 50 failed technically', other_banks_same_time='2 of 400 failed technically',
                 failed_attempt_references=['d0000001/1 (M3)'])

    def draft(self, owner, message):
        return dict(owner=owner, why='', check_next='', subject='', message=message)

    def run_with(self, *answers):
        left = list(answers)

        class Fake:
            def complete(self, system, user, schema):
                if not left:
                    raise RuntimeError('plan limit')
                return left.pop(0), {}
        return write_up(self.FACTS, Fake())

    def test_invented_figure_is_caught(self):
        d = self.draft('bank', 'We saw 77 failures')
        self.assertEqual(self.run_with(d, d)['problems'], ['77'])

    def test_second_try_can_fix_it(self):
        self.assertEqual(self.run_with(self.draft('bank', '77 failures'), self.draft('bank', '31 of 50 failed'))['problems'], [])

    def test_wrong_pairs_percentages_and_number_words_are_caught(self):
        for text in ('50 of 30 failed', '31% failed', 'ninety failed'):
            d = self.draft('bank', text)
            self.assertTrue(self.run_with(d, d)['problems'], text)

    def test_merchant_sees_only_its_own_figures(self):
        d = self.draft('merchant', 'm3: 30 of 30 failed. Overall 31 of 50 failed')
        self.assertTrue(self.run_with(d, d)['problems'])
        d = self.draft('merchant', 'm1 fails')
        self.assertTrue(self.run_with(d, d)['problems'])

    def test_other_merchant_must_not_be_named(self):
        d = self.draft('merchant', 'M3 fails, M1 is fine')
        self.assertEqual(self.run_with(d, d)['problems'], ['names merchant M1'])
        self.assertEqual(self.run_with(self.draft('merchant', 'M3 fails, others are fine'))['problems'], [])

    def test_without_ai_people_still_get_the_facts(self):
        r = self.run_with()
        self.assertEqual(r['by'], 'template')
        self.assertIn('31 of 50', r['message'])


class Breaker(unittest.TestCase):
    T = at(DAY0, '05:00')

    def feed(self, tech, up, t=T):
        h = BankHealth()
        h.report([('B', t, 'TECH', tech), ('B', t, 'UP', up)])
        h.update(t + 1)
        return h.b['B'].state

    def test_low_balance_is_not_an_outage(self):
        self.assertEqual(self.feed(1, 99), 'CLOSED')

    def test_outage_pauses(self):
        self.assertEqual(self.feed(20, 0), 'OPEN')

    def test_small_bank_pauses_on_six_failures(self):
        self.assertEqual(self.feed(6, 0), 'OPEN')
        self.assertEqual(self.feed(5, 0), 'CLOSED')

    def test_one_broken_merchant_does_not_pause_the_bank(self):
        h = BankHealth()
        h.report([('B', self.T, 'TECH', 60, 'M3', 1), ('B', self.T, 'UP', 20, 'M1', 1), ('B', self.T, 'UP', 20, 'M2', 2)])
        h.update(self.T + 1)
        self.assertEqual((h.b['B'].state, h.log[0]['state']), ('CLOSED', 'WATCH'))
        h.report([('B', self.T + 2, 'TECH', 60, 'M1', 1), ('B', self.T + 2, 'TECH', 60, 'M2', 2)])
        h.update(self.T + 3)
        self.assertEqual(h.b['B'].state, 'OPEN')

    def test_broken_retry_path_does_not_pause_the_bank(self):
        h = BankHealth()
        h.report([('B', self.T, 'TECH', 60, 'M1', 2), ('B', self.T, 'UP', 40, 'M1', 1)])
        h.update(self.T + 1)
        self.assertEqual(h.b['B'].state, 'CLOSED')

    def test_only_one_merchant_at_a_bank_still_pauses(self):
        h = BankHealth()
        h.report([('B', self.T, 'TECH', 30, 'M1', 1)])
        h.update(self.T + 1)
        self.assertEqual(h.b['B'].state, 'OPEN')

    def test_old_failures_do_not_pause_again_after_recovery(self):
        h = BankHealth()
        h.report([('B', self.T, 'TECH', 30)])
        h.update(self.T + 1)
        h.update(self.T + 902)                                               # probe asked for
        h.report([('B', self.T + 902, 'UP', 10)])
        h.update(self.T + 910)
        self.assertEqual(h.b['B'].state, 'OPEN')                             # slow answers may still come
        h.update(self.T + 1040)
        self.assertEqual(h.b['B'].state, 'RAMP')
        h.report([('B', self.T + 2, 'TECH', 50)])                            # late answers from before the pause
        h.update(self.T + 1041)
        self.assertEqual(h.b['B'].state, 'RAMP')


class Policy(unittest.TestCase):
    def test_hold_limit_leaves_room_for_every_attempt(self):
        for tpl, gaps in TEMPLATES.items():
            t = hold_limit(DAY0 + DAY, 0, tpl)
            for g in gaps:
                self.assertFalse(in_peak(t))
                t = next_free(t + g)
            self.assertLess(t, DAY0 + DAY)

    def test_back_skips_peak(self):
        self.assertEqual(back(at(DAY0, '13:30'), 3600), at(DAY0, '09:30'))

    def test_guard_off_is_the_normal_schedule(self):
        """A dead guard must change nothing compared with no guard."""
        out = {'SBI': [('05:00', 2)]}
        a = day(out, 'hourly', False, n=1500)
        b = day(out, 'hourly', True, n=1500, cfg=Config(snapshot_ttl_s=-1))
        self.assertEqual(a['per'], b['per'])


if __name__ == '__main__':
    unittest.main()

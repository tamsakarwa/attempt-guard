"""python -m unittest  (runs this file and test_rebuild.py)"""
import unittest

import numpy as np
import pandas as pd

import sim_normal
from safety import is_peak, is_peak_ts, next_allowed


class PeakHours(unittest.TestCase):
    def test_window_edges_on_whole_seconds(self):
        want = {'09:59:59': False, '10:00:00': True, '12:59:59': True, '13:00:00': False,
                '16:59:59': False, '17:00:00': True, '21:29:59': True, '21:30:00': False}
        for hms, peak in want.items():
            self.assertEqual(is_peak_ts(f'2026-11-05 {hms}'), peak, hms)

    def test_fraction_that_rounds_to_10am_is_peak(self):
        # the 11 Dec bug: 09:59:59.6 was let through, then written as 10:00:00
        self.assertTrue(is_peak_ts(pd.Timestamp('2026-11-05 09:59:59.6')))
        self.assertTrue(is_peak(10 * 3600 - 0.4))
        self.assertFalse(is_peak(10 * 3600 - 0.6))

    def test_next_allowed_never_returns_a_peak_time(self):
        t = np.arange(-86400, 2 * 86400, 0.3)
        self.assertFalse(is_peak(next_allowed(t)).any())
        self.assertEqual(next_allowed(10 * 3600 - 0.4)[0], 13 * 3600)
        self.assertEqual(next_allowed(16 * 3600)[0], 16 * 3600)

    def test_generator_uses_the_same_rule(self):
        rng = np.random.default_rng(0)
        t = rng.uniform(-7 * 86400, 31 * 86400, 300_000)
        self.assertFalse(is_peak(sim_normal.peak_shift(t, rng)).any())


if __name__ == '__main__':
    unittest.main()

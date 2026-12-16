"""Same seed, same content: two builds of a 1% month must give the same content hash, and with
the numpy and pandas versions pinned in requirements.txt it must equal the stored hash."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

import numpy
import pandas

HERE = os.path.dirname(os.path.abspath(__file__))
# Content hash of a 1% month (seed 7) built with numpy 2.5.3 and pandas 3.0.6 on Python 3.14.
# Update it whenever sim_normal.py changes on purpose, and say why in the commit message.
EXPECTED_1PCT = 'a0422b4b70452aba'


def pinned():
    with open(os.path.join(HERE, 'requirements.txt'), encoding='utf-8') as fh:
        return dict(line.strip().split('==', 1) for line in fh if '==' in line)


class Rebuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hashes = []
        with tempfile.TemporaryDirectory() as tmp:
            for run in ('a', 'b'):
                out = os.path.join(tmp, run)
                subprocess.run([sys.executable, os.path.join(HERE, 'sim_normal.py'), '--scale', '0.01', '--out', out],
                               check=True, capture_output=True)
                with open(os.path.join(out, 'summary.json'), encoding='utf-8') as fh:
                    cls.hashes.append(json.load(fh)['sha256_16'])

    def test_two_builds_match(self):
        self.assertEqual(self.hashes[0], self.hashes[1])
        self.assertGreaterEqual(len(self.hashes[0]), 10)

    def test_matches_stored_hash(self):
        pins = pinned()
        if (numpy.__version__, pandas.__version__) != (pins.get('numpy'), pins.get('pandas')):
            self.skipTest('numpy/pandas differ from requirements.txt, so the stored hash does not apply')
        self.assertEqual(self.hashes[0], EXPECTED_1PCT)


if __name__ == '__main__':
    unittest.main()

import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import synth_scan as sc  # noqa: E402


def boom(n=60000, mean_gap=500, seed=1, hazard=None):
    """Slow drift down with upward spikes; hazard(age)->prob per tick lets us plant timing."""
    rng = np.random.default_rng(seed)
    r = -2e-5 + rng.normal(0, 1e-5, n)
    age = 0
    for i in range(n):
        age += 1
        pr = hazard(age) if hazard else 1.0 / mean_gap
        if rng.random() < pr:
            r[i] += 0.002
            age = 0
    return 100 * np.exp(np.cumsum(r))


class Synth(unittest.TestCase):
    def test_detect_spikes_and_direction(self):
        p = boom(20000)
        up = sc.detect_spikes(p, +1)
        down = sc.detect_spikes(p, -1)
        self.assertGreater(len(up), 10)
        self.assertEqual(len(down), 0)

    def test_memoryless_not_flagged(self):
        res = sc.spike_timing(boom(80000, seed=2), +1, sims=300)
        self.assertGreater(res["p_hazard"], 0.01)

    def test_planted_timing_flagged(self):
        haz = lambda a: 0.0005 if a < 400 else 0.01        # spikes become far likelier after 400 ticks
        res = sc.spike_timing(boom(80000, seed=3, hazard=haz), +1, sims=300)
        self.assertLessEqual(res["p_hazard"], 0.01)

    def test_hazard_table_exposure(self):
        obs, expo = sc.hazard_table(np.array([10, 30]), 5, edges=[1, 11, 100])
        self.assertEqual(list(obs), [1, 1])
        self.assertEqual(list(expo), [10 + 10 + 5, 0 + 20 + 0])

    def test_scan_and_error_isolation(self):
        t = 1.7e9 + np.arange(30000) * 1.0
        d = {"t": t, "p": boom(30000)}
        row = sc.scan_symbol("BOOM500", 1, 2.0, None, loader=lambda s, p: d)
        self.assertIn("short", row["fixed"])
        self.assertEqual(row["variants"], 36)
        txt = sc.format_scan([row, {"symbol": "XXX", "error": "bad"}], 2.0, None)
        self.assertIn("ERROR", txt)
        self.assertIn("BOOM500", txt)

    def test_report_text(self):
        res = sc.spike_timing(boom(60000, seed=4), +1, sims=100)
        txt = sc.format_spikes("BOOM500", 1, res, 0.0)
        self.assertIn("SPIKE TIMING", txt)
        self.assertIn("constant-chance test", txt)


if __name__ == "__main__":
    unittest.main()

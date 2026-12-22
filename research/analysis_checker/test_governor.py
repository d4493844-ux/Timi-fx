import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import risk_governor as rg  # noqa: E402


def boomish(n=1004, seed=1):
    """BOOM500 SELL shape: wins often, loses big, averages -1.56 bps."""
    rng = np.random.default_rng(seed)
    win = rng.random(n) < 0.70
    net = np.where(win, rng.normal(6, 2, n), -np.abs(rng.normal(16, 6, n)))
    net = np.clip(net, -25.6, None)
    return (net - (net.mean() + 1.56)) / 1e4


class Sizing(unittest.TestCase):
    def test_cap_matches_the_arithmetic(self):
        # 1% of the account on a 100 bps gap doubled to 200 bps => 0.5x exposure
        self.assertAlmostEqual(rg.max_exposure(0.01, 100.0, safety=2.0), 0.5, places=9)
        self.assertAlmostEqual(rg.max_exposure(0.02, 50.0, safety=1.0), 4.0, places=9)
        self.assertEqual(rg.max_exposure(0.01, 0.0), 0.0)

    def test_one_gap_costs_the_budget_and_no_more(self):
        for risk, gap in ((0.01, 60.0), (0.005, 149.0), (0.02, 95.0)):
            e = rg.max_exposure(risk, gap)
            loss = e * (gap * rg.SAFETY / 1e4)
            self.assertAlmostEqual(loss, risk, places=9)

    def test_lot_hint(self):
        self.assertAlmostEqual(rg.lot_hint(1000.0, 0.5, 250.0), 2.0, places=9)
        self.assertEqual(rg.lot_hint(1000.0, 0.5, 0.0), 0.0)


class HalfLife(unittest.TestCase):
    def test_halving_size_roughly_doubles_the_life(self):
        net = boomish()
        a, b = rg.half_life(net, 1.0), rg.half_life(net, 0.5)
        self.assertGreater(b / a, 1.8)
        self.assertLess(b / a, 2.3)

    def test_positive_edge_never_halves(self):
        self.assertEqual(rg.half_life(np.full(100, 0.001), 1.0), float("inf"))

    def test_tail_injection_shortens_life(self):
        net = boomish()
        self.assertLess(rg.half_life(net, 1.0, tail_bps=150.0, tail_rate=0.01), rg.half_life(net, 1.0))


class Governor(unittest.TestCase):
    def test_sizing_down_removes_ruin(self):
        net = boomish()
        big = rg.simulate(net, 10.0, trades=600, sims=400, tail_bps=60.0, tail_rate=0.01)
        small = rg.simulate(net, 0.8, trades=600, sims=400, tail_bps=60.0, tail_rate=0.01)
        self.assertGreater(big["p_ruin"], 0.9)
        self.assertLess(small["p_ruin"], 0.05)
        self.assertGreater(small["median_end"], big["median_end"])

    def test_direction_never_reverses(self):
        """No setting can make a negative-average strategy end above the start in the median."""
        net = boomish()
        for exposure in (0.2, 0.5, 1.0, 3.0):
            s = rg.simulate(net, exposure, trades=1500, sims=300, daily_cap=0.02, siphon=0.5,
                            tail_bps=60.0, tail_rate=0.01)
            self.assertLess(s["median_end"], 1.0)

    def test_session_cap_stops_trading_and_saves_money(self):
        net = np.full(400, -0.0005)
        capped = rg.simulate(net, 5.0, trades=200, sims=200, session_len=20, daily_cap=0.02)
        free = rg.simulate(net, 5.0, trades=200, sims=200, session_len=20, daily_cap=None)
        self.assertLess(capped["trades_taken"], free["trades_taken"] * 0.75)
        self.assertGreater(capped["median_end"], free["median_end"])

    def test_siphon_locks_money_and_cuts_drawdown(self):
        rng = np.random.default_rng(3)
        pos = rng.normal(0.0008, 0.004, 1200)          # a winning run, so there are highs to take from
        off = rg.simulate(pos, 1.0, trades=800, sims=400, siphon=0.0)
        on = rg.simulate(pos, 1.0, trades=800, sims=400, siphon=0.5)
        self.assertGreater(on["median_locked"], 0.2)
        self.assertEqual(off["median_locked"], 0.0)
        self.assertLess(on["dd95"], off["dd95"])
        self.assertLess(on["median_end"], off["median_end"])      # locked money stops compounding: the honest cost

    def test_equity_never_goes_negative(self):
        net = np.array([-0.4, 0.01] * 50)              # a 40% loss at 5x is more than the account
        s = rg.simulate(net, 5.0, trades=100, sims=100)
        self.assertGreaterEqual(s["median_end"], 0.0)
        self.assertTrue(np.isfinite(s["median_end"]))

    def test_report_runs_and_stays_honest(self):
        txt = rg.report(boomish(), "BOOM500", 500, 60.0, trades=600, sims=200)
        self.assertIn("Size cap", txt)
        self.assertIn("TWO CAPS", txt)
        self.assertIn("capital halves in", txt)
        self.assertIn("does not", txt)
        with self.assertRaises(ValueError):
            rg.simulate([0.01], 1.0)

    def test_measured_gaps_cover_his_symbols(self):
        for sym in ("BOOM500", "CRASH500", "JD25", "JD75"):
            self.assertIn(sym, rg.MEASURED_GAP_BPS)
            self.assertGreater(rg.MEASURED_GAP_BPS[sym], 20.0)


class BleedCap(unittest.TestCase):
    def test_solves_for_the_requested_half_life(self):
        net = boomish()
        for target in (2000.0, 5000.0, 20000.0):
            f = rg.bleed_exposure(net, target)
            self.assertAlmostEqual(rg.half_life(net, f), target, delta=target * 0.02)

    def test_smaller_size_for_a_longer_life(self):
        net = boomish()
        self.assertGreater(rg.bleed_exposure(net, 2000.0), rg.bleed_exposure(net, 20000.0))

    def test_a_winning_strategy_has_no_bleed_cap(self):
        net = np.full(500, 0.0004)
        self.assertEqual(rg.bleed_exposure(net, 1e6), 50.0)

    def test_tail_injection_tightens_the_cap(self):
        net = boomish()
        self.assertLess(rg.bleed_exposure(net, 5000.0, tail_bps=60.0, tail_rate=0.01),
                        rg.bleed_exposure(net, 5000.0))

    def test_the_smaller_cap_is_the_one_used(self):
        net = boomish()
        # a tiny measured gap makes the spike cap generous, so the bleed must take over
        txt = rg.report(net, "BOOM500", 20, 25.0, trades=600, sims=120, safety=1.0, min_half_life_sessions=250)
        self.assertIn("THE BLEED BINDS", txt)
        self.assertIn("The spike is not what ruins you here", txt)
        # with a POSITIVE average trade there is no bleed to cap, so the spike has to be the binding one
        rng = np.random.default_rng(3)
        good = rng.normal(0.0004, 0.002, 1200)
        txt2 = rg.report(good, "X", 1000, 900.0, trades=600, sims=120, safety=1.0, min_half_life_sessions=250)
        self.assertIn("THE SPIKE BINDS", txt2)
        self.assertNotIn("The spike is not what ruins you here", txt2)

    def test_both_caps_are_always_printed(self):
        txt = rg.report(boomish(), "BOOM500", 20, 25.0, trades=400, sims=80, safety=1.0)
        self.assertIn("survive one spike", txt)
        self.assertIn("keep the bleed tolerable", txt)
        self.assertIn("TWO CAPS", txt)

    def test_governed_row_meets_its_half_life_target(self):
        net = boomish()
        f = rg.bleed_exposure(net, 250 * 20, tail_bps=25.0, tail_rate=1 / len(net))
        s = rg.simulate(net, f, trades=2000, sims=300, tail_bps=25.0, tail_rate=1 / len(net))
        self.assertGreaterEqual(s["half_life"], 250 * 20 * 0.95)
        self.assertLess(s["p_ruin"], 0.05)


class MinimumLot(unittest.TestCase):
    def test_minimum_lot_too_big_is_called_out(self):
        cap = rg.max_exposure(0.01, 60.0)                      # 0.833x
        out = "\n".join(rg.lot_verdict(equity=20.0, exposure=cap, price=1300.0, min_lot=0.2))
        self.assertIn("DOES NOT FIT", out)
        self.assertIn("13.0x your equity", out)

    def test_minimum_lot_fits_on_a_bigger_account(self):
        cap = rg.max_exposure(0.01, 60.0)
        out = "\n".join(rg.lot_verdict(equity=2000.0, exposure=cap, price=1300.0, min_lot=0.2))
        self.assertIn("fits", out)
        self.assertNotIn("DOES NOT FIT", out)

    def test_min_safe_equity_arithmetic(self):
        cap = rg.max_exposure(0.01, 60.0)
        need = rg.min_safe_equity(0.2, 1300.0, cap)
        self.assertAlmostEqual(need * cap, 0.2 * 1300.0, places=6)
        self.assertAlmostEqual(rg.lot_hint(need, cap, 1300.0), 0.2, places=9)

    def test_report_accepts_lot_arguments(self):
        txt = rg.report(boomish(), "BOOM500", 20, 60.0, trades=400, sims=120, price=1300.0, min_lot=0.2)
        self.assertIn("DOES NOT FIT", txt)

    def test_cached_price_missing_is_none(self):
        self.assertIsNone(rg.cached_price("NOSUCHSYMBOL123"))


if __name__ == "__main__":
    unittest.main()

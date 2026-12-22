import asyncio
import math
import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import touch_quote_scan as tq  # noqa: E402


class FakeGateway(tq.Gateway):
    """Answers like Deriv, offline. pricing='cont' quotes the continuous formula, 'disc' the tick-checked
    probability, each plus a markup on both sides. menu='step' offers no touch contracts."""

    def __init__(self, pricing="cont", markup=0.02, menu="vol", interval=2.0, seed=3):
        super().__init__(pause=0.0)
        self.pricing, self.markup, self.menu, self.interval = pricing, markup, menu, interval
        self.sigma = 1.0 * math.sqrt(interval / tq.YEAR_SECONDS)
        rng = np.random.default_rng(seed)
        self.prices = 1000.0 * np.exp(np.cumsum(rng.normal(0, self.sigma, 5000)))
        inc = tq.gaussian_increments(self.sigma, 12, 200_000, seed=99)
        self.ext = tq.simulate_max(inc, 12)
        self.sent = []

    async def call(self, msg):
        if any(k in msg for k in tq.FORBIDDEN):
            raise RuntimeError("this script never sends buy, sell or authorise requests")
        self.sent.append(msg)
        if "contracts_for" in msg:
            if self.menu == "step":
                return {"contracts_for": {"available": [{"contract_category": "multiplier", "contract_type": "MULTUP"}]}}
            rows = [{"contract_type": c, "contract_category": "touchnotouch", "min_contract_duration": "5t",
                     "max_contract_duration": "365d", "barriers": 1} for c in ("ONETOUCH", "NOTOUCH")]
            return {"contracts_for": {"available": rows}}
        if "ticks_history" in msg:
            return {"history": {"prices": self.prices.round(2).tolist(),
                                "times": (1.7e9 + self.interval * np.arange(5000)).tolist()}, "pip_size": 2}
        if "proposal" in msg:
            n = int(msg["duration"])
            off = float(msg["barrier"])
            spot = float(self.prices.round(2)[-1])
            b_log = math.log(1 + off / spot)
            if self.pricing == "cont":
                p = tq.cont_touch(b_log / self.sigma, n)
            else:
                p, _ = tq.disc_touch(self.ext, n, b_log)
            p = p if msg["contract_type"] == "ONETOUCH" else 1 - p
            return {"proposal": {"ask_price": round(10 * min(p + self.markup, 0.99), 2), "payout": 10}}
        return {"error": {"message": "unknown"}}


def run_scan(gw, symbol="R_100"):
    args = tq.parse_args(["--symbols", symbol, "--paths", "100000"])
    return asyncio.run(tq.scan_symbol(gw, symbol, args))


class TestPricing(unittest.TestCase):
    def test_continuous_formula(self):
        self.assertAlmostEqual(tq.cont_touch(1.0, 5), 2 * (1 - tq.phi_cdf(1 / math.sqrt(5))), places=12)
        self.assertAlmostEqual(tq.cont_touch(0.0, 5), 1.0)
        self.assertAlmostEqual(tq.cont_touch(-2.0, 5), tq.cont_touch(2.0, 5))

    def test_one_tick_is_a_plain_tail(self):
        ext = tq.simulate_max(tq.gaussian_increments(1.0, 2, 400_000), 2)
        p, se = tq.disc_touch(ext, 1, 1.0)
        self.assertLess(abs(p - (1 - tq.phi_cdf(1.0))), 4 * se)

    def test_discrete_below_continuous_and_bgk_close(self):
        ext = tq.simulate_max(tq.gaussian_increments(1.0, 10, 400_000), 10)
        for n in (5, 10):
            for d in (0.5, 1.0, 2.0, 3.0):
                p, _ = tq.disc_touch(ext, n, d)
                self.assertLess(p, tq.cont_touch(d, n) - 0.05)
                self.assertLess(abs(p - tq.bgk_touch(d, n)), 0.02)

    def test_down_barriers_symmetric(self):
        ext = tq.simulate_max(tq.gaussian_increments(1.0, 5, 400_000), 5)
        up, se = tq.disc_touch(ext, 5, 1.5)
        dn, _ = tq.disc_touch(ext, 5, -1.5)
        self.assertLess(abs(up - dn), 5 * se)

    def test_helpers(self):
        self.assertEqual(tq.parse_duration("5t"), (5, "t"))
        self.assertEqual(tq.parse_duration("15s"), (15, "s"))
        self.assertEqual(tq.offset_str(0.53, 2), "+0.53")
        self.assertEqual(tq.offset_str(-1.2, 3), "-1.200")
        self.assertAlmostEqual(tq.round_to_pip(0.5349, 0.01), 0.53)
        self.assertAlmostEqual(tq.published_vol("R_100"), 1.0)
        self.assertAlmostEqual(tq.published_vol("1HZ75V"), 0.75)
        self.assertIsNone(tq.published_vol("stpRNG"))

    def test_duration_plan(self):
        offers = [{"contract_type": "ONETOUCH", "min_contract_duration": "5t", "max_contract_duration": "10t"}]
        self.assertEqual(tq.plan_durations(offers, [3, 5, 7, 10, 12], 2.0), [(5, "t", 5), (7, "t", 7), (10, "t", 10)])
        offers = [{"contract_type": "ONETOUCH", "min_contract_duration": "15s", "max_contract_duration": "1d"}]
        self.assertEqual(tq.plan_durations(offers, [5], 1.0)[0], (15, "s", 15))
        self.assertEqual(tq.plan_durations([], [5], 1.0), [])


class TestScan(unittest.TestCase):
    def test_continuous_pricing_is_detected_and_no_touch_underpriced(self):
        rows, notes = run_scan(FakeGateway(pricing="cont"))
        self.assertTrue(rows)
        model, mc, md = tq.classify(rows)
        self.assertEqual(model, "CONTINUOUS")
        best = max(r["edge_notouch"] for r in rows)
        self.assertGreater(best, 0.05)

    def test_discrete_pricing_is_detected_and_no_edge(self):
        rows, _ = run_scan(FakeGateway(pricing="disc"))
        model, _, _ = tq.classify(rows)
        self.assertEqual(model, "DISCRETE")
        self.assertLess(max(max(r["edge_touch"], r["edge_notouch"]) for r in rows), 0.0)

    def test_markup_is_measured(self):
        rows, _ = run_scan(FakeGateway(pricing="disc", markup=0.02))
        self.assertAlmostEqual(float(np.mean([r["overround"] for r in rows if r["overround"] is not None])), 0.04, delta=0.01)

    def test_step_menu_reports_no_touch(self):
        rows, notes = run_scan(FakeGateway(menu="step"), "stpRNG")
        self.assertEqual(rows, [])
        self.assertIn("no touch or no-touch contracts offered", " ".join(notes))

    def test_never_sends_a_buy(self):
        gw = FakeGateway()
        run_scan(gw)
        self.assertTrue(gw.sent)
        for m in gw.sent:
            for k in tq.FORBIDDEN:
                self.assertNotIn(k, m)
        with self.assertRaises(RuntimeError):
            asyncio.run(tq.Gateway.call(gw, {"buy": 1, "price": 1}))

    def test_report_prints_verdict(self):
        rows, _ = run_scan(FakeGateway(pricing="cont"))
        text = "\n".join(tq.report("R_100", rows))
        self.assertIn("Deriv mid sits closer to: CONTINUOUS", text)
        self.assertIn("best cell: NO TOUCH", text)


if __name__ == "__main__":
    unittest.main()


class FamilyBar(unittest.TestCase):
    """A per-cell bar of three standard errors ignores how many cells were looked at."""

    def test_the_bar_rises_with_the_number_of_cells(self):
        self.assertGreater(tq.family_z(300), tq.family_z(20))
        self.assertAlmostEqual(tq.family_z(300), 3.59, delta=0.05)
        self.assertAlmostEqual(tq.family_z(150), 3.40, delta=0.05)

    def test_it_never_falls_below_three(self):
        for n in (1, 2, 5):
            self.assertGreaterEqual(tq.family_z(n), 3.0)

    def test_the_options_gateway_is_a_fallback(self):
        self.assertIn("api.derivws.com", " ".join(tq.GATEWAYS))
        self.assertTrue(tq.GATEWAYS[-1].endswith("public"), "it should be tried last, not first")

    def test_the_report_names_the_bar_and_the_markup(self):
        rows = [{"symbol": "R_100", "duration": "5t", "ticks": 5, "k_target": 1.0, "barrier": "+0.31",
                 "d_sd": 1.0, "cont": 0.65, "bgk": 0.48, "disc": 0.4875, "disc_se": 0.0008,
                 "disc_nm1": 0.45, "disc_np1": 0.52, "boot": 0.4880,
                 "touch_ask": 0.65, "notouch_ask": 0.43, "touch_err": "", "notouch_err": "",
                 "overround": 0.08, "deriv_mid": 0.61,
                 "edge_touch": -0.1625, "edge_notouch": 0.0825}]
        txt = "\n".join(tq.report("R_100", rows))
        self.assertIn("Bonferroni over", txt)
        self.assertIn("survives the markup", txt)

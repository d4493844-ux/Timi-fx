import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import execution as ex  # noqa: E402


def inst(**kw):
    d = dict(symbol="T", spread_bps=0.0, contract_size=1.0, min_lot=0.01, lot_step=0.01, leverage=1e9)
    d.update(kw)
    return ex.Instrument(**d)


class Once(ex.Strategy):
    """Opens one position on tick `at` and never acts again, so a fill can be checked by hand."""

    def __init__(self, side, lots=1.0, at=0, stop=None, target=None):
        self.side, self.lots, self.at, self.stop, self.target = side, lots, at, stop, target
        self.done = False

    def on_tick(self, br, i, mid):
        if i == self.at and not self.done:
            self.done = (br.buy if self.side == ex.BUY else br.sell)(self.lots, stop=self.stop, target=self.target)


class NoLookAhead(unittest.TestCase):
    def test_order_fills_on_the_next_tick_not_this_one(self):
        p = [100.0, 110.0, 110.0]
        br = ex.BacktestBroker(inst(), 1000.0)
        r = ex.run(br, Once(ex.BUY, 1.0, at=0), p)
        self.assertEqual(r.closed[0].entry, 110.0)            # decided at 100, filled at 110
        self.assertEqual(r.closed[0].entry_i, 1)

    def test_a_price_spike_after_the_decision_is_paid_for(self):
        """The engine must not let a strategy capture a move it used to decide."""
        br = ex.BacktestBroker(inst(), 1000.0)
        r = ex.run(br, Once(ex.BUY, 1.0, at=0), [100.0, 50.0, 50.0])
        self.assertAlmostEqual(r.closed[0].net_bps(), 0.0, places=6)   # entered at 50, exited at 50
        self.assertEqual(r.closed[0].entry, 50.0)

    def test_equity_curve_has_one_point_per_tick(self):
        br = ex.BacktestBroker(inst(), 1000.0)
        r = ex.run(br, Once(ex.BUY, 1.0, at=0), np.full(50, 100.0))
        self.assertEqual(len(r.equity_curve), 50)


class Spread(unittest.TestCase):
    def test_buy_pays_the_ask_and_sell_receives_the_bid(self):
        i = inst(spread_bps=20.0)
        self.assertAlmostEqual(i.fill_price(100.0, ex.BUY), 100.1, places=9)
        self.assertAlmostEqual(i.fill_price(100.0, ex.SELL), 99.9, places=9)

    def test_round_trip_at_a_flat_price_costs_exactly_the_spread(self):
        br = ex.BacktestBroker(inst(spread_bps=20.0), 1000.0)
        r = ex.run(br, Once(ex.BUY, 1.0, at=0), np.full(10, 100.0))
        self.assertAlmostEqual(r.closed[0].net_bps(), -20.0, delta=0.05)
        self.assertAlmostEqual(br.equity, 1000.0 - 0.2, places=9)

    def test_zero_spread_and_no_move_is_exactly_zero(self):
        br = ex.BacktestBroker(inst(), 1000.0)
        r = ex.run(br, Once(ex.SELL, 1.0, at=0), np.full(10, 100.0))
        self.assertAlmostEqual(r.closed[0].net_bps(), 0.0, places=9)
        self.assertAlmostEqual(br.equity, 1000.0, places=9)

    def test_slippage_is_charged_on_top_and_always_against_you(self):
        i = inst(spread_bps=0.0, slippage_bps=10.0)
        self.assertGreater(i.fill_price(100.0, ex.BUY), 100.0)
        self.assertLess(i.fill_price(100.0, ex.SELL), 100.0)


class GapThroughStops(unittest.TestCase):
    def test_a_spike_fills_far_past_the_stop(self):
        """The single most important behaviour: the loss is the gap, not the stop distance."""
        p = [100.0, 100.0, 101.5, 101.5]                       # 150 bps spike against a short
        br = ex.BacktestBroker(inst(), 1000.0)
        r = ex.run(br, Once(ex.SELL, 1.0, at=0, stop=100.2), p)   # stop placed 20 bps away
        t = r.closed[0]
        self.assertEqual(t.reason, "stop gapped")
        self.assertAlmostEqual(t.exit, 101.5, places=9)
        self.assertAlmostEqual(t.net_bps(), -150.0, delta=0.01)   # not the -20 the stop implied

    def test_a_gentle_cross_fills_near_the_stop(self):
        p = [100.0, 100.0, 100.2001, 100.3]
        br = ex.BacktestBroker(inst(), 1000.0)
        r = ex.run(br, Once(ex.SELL, 1.0, at=0, stop=100.2), p)
        self.assertAlmostEqual(r.closed[0].net_bps(), -20.01, delta=0.1)

    def test_stops_and_targets_work_on_both_sides(self):
        br = ex.BacktestBroker(inst(), 1000.0)
        r = ex.run(br, Once(ex.BUY, 1.0, at=0, stop=99.0), [100.0, 100.0, 98.0, 98.0])
        self.assertLess(r.closed[0].net_bps(), -190.0)
        br2 = ex.BacktestBroker(inst(), 1000.0)
        r2 = ex.run(br2, Once(ex.BUY, 1.0, at=0, target=101.0), [100.0, 100.0, 101.2, 101.2])
        self.assertEqual(r2.closed[0].reason, "target")
        self.assertGreater(r2.closed[0].net_bps(), 100.0)

    def test_stop_is_checked_before_a_new_order_can_fill(self):
        """A stop must not be skipped because the strategy acted on the same tick."""
        p = [100.0, 100.0, 105.0, 105.0, 105.0]
        br = ex.BacktestBroker(inst(), 1000.0)
        r = ex.run(br, Once(ex.SELL, 1.0, at=0, stop=100.2), p)
        self.assertEqual(len(r.closed), 1)
        self.assertEqual(r.closed[0].exit_i, 2)


class LotRules(unittest.TestCase):
    def test_below_the_minimum_is_rejected_not_rounded_up(self):
        i = inst(min_lot=0.2, lot_step=0.01)
        self.assertEqual(i.round_lots(0.19), 0.0)
        self.assertAlmostEqual(i.round_lots(0.204), 0.2, places=9)
        self.assertAlmostEqual(i.round_lots(0.207), 0.21, places=9)

    def test_broker_refuses_an_order_under_the_minimum_with_a_reason(self):
        br = ex.BacktestBroker(inst(min_lot=0.2), 1000.0)
        r = ex.run(br, Once(ex.BUY, 0.05, at=0), np.full(5, 100.0))
        self.assertEqual(len(r.closed), 0)
        self.assertTrue(any("below broker minimum" in x for x in r.rejected))

    def test_a_nan_size_returns_zero_instead_of_crashing(self):
        i = inst(min_lot=0.2)
        self.assertEqual(i.round_lots(float("nan")), 0.0)
        self.assertEqual(inst(lot_step=0.0).round_lots(1.0), 0.0)
        br = ex.BacktestBroker(i, 1000.0)
        r = ex.run(br, Once(ex.BUY, float("nan"), at=0), np.full(5, 100.0))
        self.assertEqual(len(r.closed), 0)
        self.assertTrue(any("below broker minimum" in x for x in r.rejected))

    def test_max_lot_is_respected(self):
        self.assertAlmostEqual(inst(max_lot=2.0).round_lots(50.0), 2.0, places=9)


class SizeCap(unittest.TestCase):
    def test_an_order_over_the_cap_is_refused(self):
        br = ex.BacktestBroker(inst(min_lot=0.01), 1000.0, ex.RiskLimits(max_exposure=1.0))
        r = ex.run(br, Once(ex.BUY, 50.0, at=0), np.full(5, 100.0))     # 50 lots = 5000 = 5x equity
        self.assertEqual(len(r.closed), 0)
        self.assertTrue(any("size cap" in x for x in r.rejected))

    def test_an_order_inside_the_cap_goes_through(self):
        br = ex.BacktestBroker(inst(min_lot=0.01), 1000.0, ex.RiskLimits(max_exposure=1.0))
        r = ex.run(br, Once(ex.BUY, 5.0, at=0), np.full(5, 100.0))      # 5 lots = 500 = 0.5x equity
        self.assertEqual(len(r.closed), 1)
        self.assertEqual(r.rejected, [])

    def test_max_lots_matches_the_cap_arithmetic(self):
        br = ex.BacktestBroker(inst(min_lot=0.01), 2000.0, ex.RiskLimits(max_exposure=0.87))
        br.mid, br.equity = 6048.47, 2000.0
        self.assertAlmostEqual(br.max_lots(), round(2000.0 * 0.87 / 6048.47 / 0.01) * 0.01, places=9)

    def test_the_real_boom500_case_is_refused_outright(self):
        """$20 equity, Boom 500 at 6048, minimum 0.2 lots, 0.87x cap: the smallest legal order is 60x the cap."""
        br = ex.BacktestBroker(inst(symbol="BOOM500", min_lot=0.2, spread_bps=2.0), 20.0,
                               ex.RiskLimits(max_exposure=0.87))
        r = ex.run(br, Once(ex.SELL, 0.2, at=0), np.full(10, 6048.47))
        self.assertEqual(len(r.closed), 0)
        self.assertTrue(any("over the 0.87x cap" in x for x in r.rejected))
        self.assertEqual(br.equity, 20.0)

    def test_no_cap_means_no_refusal(self):
        br = ex.BacktestBroker(inst(min_lot=0.01), 100.0, ex.RiskLimits())
        r = ex.run(br, Once(ex.BUY, 10.0, at=0), np.full(5, 100.0))
        self.assertEqual(len(r.closed), 1)


class SessionCapAndStopOut(unittest.TestCase):
    def test_session_halts_after_the_loss_cap(self):
        p = np.r_[np.full(3, 100.0), np.full(60, 97.0)]                 # an immediate 3% loss
        br = ex.BacktestBroker(inst(min_lot=0.01), 1000.0,
                               ex.RiskLimits(session_loss=0.02, session_len=50, max_exposure=20.0))
        r = ex.run(br, ex.FixedDirection(ex.BUY, 10.0, stop_bps=1e6, hold=1), p)
        self.assertGreaterEqual(r.halted_sessions, 1)
        self.assertTrue(any("session halted" in x for x in r.rejected))

    def test_stop_out_closes_the_position_when_margin_is_gone(self):
        p = [100.0, 100.0, 80.0, 80.0, 80.0]
        br = ex.BacktestBroker(inst(min_lot=0.01, leverage=10.0), 200.0,
                               ex.RiskLimits(stop_out_level=0.5, max_exposure=10.0))
        r = ex.run(br, Once(ex.BUY, 10.0, at=0), p)                      # 1000 of exposure on 200 equity
        self.assertEqual(r.stopped_out, 1)
        self.assertEqual(r.closed[0].reason, "stop-out")

    def test_no_stop_out_when_the_position_is_small(self):
        br = ex.BacktestBroker(inst(min_lot=0.01, leverage=10.0), 10000.0, ex.RiskLimits())
        r = ex.run(br, Once(ex.BUY, 1.0, at=0), [100.0, 100.0, 95.0, 95.0])
        self.assertEqual(r.stopped_out, 0)


class Accounting(unittest.TestCase):
    def test_equity_change_equals_the_sum_of_trade_pnl(self):
        rng = np.random.default_rng(4)
        p = 100 * np.exp(np.cumsum(rng.normal(0, 0.001, 4000)))
        i = inst(spread_bps=2.0, min_lot=0.01)
        br = ex.BacktestBroker(i, 5000.0, ex.RiskLimits(max_exposure=5.0))
        r = ex.run(br, ex.FixedDirection(ex.SELL, 1.0, stop_bps=50.0, hold=7, gap=3), p)
        self.assertGreater(len(r.closed), 50)
        self.assertAlmostEqual(r.equity - r.start_equity, sum(t.pnl(i) for t in r.closed), places=6)

    def test_net_bps_feeds_the_sizing_tools_unchanged(self):
        from analysis_checker import risk_sim
        rng = np.random.default_rng(5)
        p = 100 * np.exp(np.cumsum(rng.normal(0, 0.001, 6000)))
        br = ex.BacktestBroker(inst(spread_bps=2.0, min_lot=0.01), 5000.0, ex.RiskLimits(max_exposure=5.0))
        r = ex.run(br, ex.FixedDirection(ex.SELL, 1.0, stop_bps=40.0, hold=5, gap=2), p)
        net = np.array(r.net_bps) / 1e4
        self.assertGreater(len(net), 100)
        s = risk_sim.simulate(net, 1.0, trades=200, sims=100)
        self.assertTrue(np.isfinite(s["median_final"]))

    def test_one_position_at_a_time(self):
        class Spam(ex.Strategy):
            def on_tick(self, br, i, mid):
                br.buy(1.0)
        br = ex.BacktestBroker(inst(min_lot=0.01), 10000.0, ex.RiskLimits(max_exposure=50.0))
        r = ex.run(br, Spam(), np.full(40, 100.0))
        self.assertTrue(any("one position at a time" in x for x in r.rejected))
        self.assertLessEqual(len([t for t in r.trades if t.open]), 1)

    def test_open_position_is_closed_at_the_end_of_data(self):
        br = ex.BacktestBroker(inst(min_lot=0.01), 1000.0)
        r = ex.run(br, Once(ex.BUY, 1.0, at=0), np.full(6, 100.0))
        self.assertEqual(len(r.closed), 1)
        self.assertEqual(r.closed[0].reason, "end of data")

    def test_summary_reports_the_rejections(self):
        br = ex.BacktestBroker(inst(min_lot=0.2), 20.0, ex.RiskLimits(max_exposure=0.87))
        r = ex.run(br, Once(ex.SELL, 0.2, at=0), np.full(10, 6048.47))
        txt = r.summary()
        self.assertIn("orders rejected", txt)
        self.assertIn("reasons:", txt)
        self.assertIn("NOTHING TRADED", txt)

    def test_rejection_log_is_capped_but_the_count_is_not(self):
        br = ex.BacktestBroker(inst(min_lot=0.2), 20.0, ex.RiskLimits(max_exposure=0.87))
        r = ex.run(br, ex.FixedDirection(ex.SELL, 0.2, hold=1, gap=0), np.full(3000, 6048.47))
        self.assertEqual(r.rejected_total, 3000)
        self.assertLessEqual(len(r.rejected), ex.BacktestBroker.REJECT_LOG_CAP)
        self.assertIn("3,000", r.summary())


class AgainstTheVectorizedVersion(unittest.TestCase):
    def test_the_vectorized_backtest_is_the_one_that_flatters(self):
        """Same trades, same data: the naive version assumes stops fill at the stop and ignores the spread."""
        rng = np.random.default_rng(6)
        base = rng.normal(0, 0.0002, 30000)
        spike = rng.random(30000) < 1 / 400.0
        r = np.where(spike, 0.004, base)
        p = 6000 * np.exp(np.cumsum(r))
        i = inst(spread_bps=2.0, min_lot=0.01)
        br = ex.BacktestBroker(i, 100000.0, ex.RiskLimits(max_exposure=5.0))
        res = ex.run(br, ex.FixedDirection(ex.SELL, 1.0, stop_bps=20.0, hold=5, gap=1), p)
        real = np.array(res.net_bps)
        gapped = [t for t in res.closed if t.reason == "stop gapped"]
        self.assertGreater(len(gapped), 5)
        self.assertLess(min(t.net_bps() for t in gapped), -20.0 - i.spread_bps)   # worse than the stop promised
        naive = np.clip(real, -20.0, None)                                        # what assuming a clean stop gives
        self.assertLess(real.mean(), naive.mean())


class CliHelpers(unittest.TestCase):
    def test_comparison_isolates_the_gap_through_assumption(self):
        p = [100.0, 100.0, 101.5, 101.5, 101.5]
        br = ex.BacktestBroker(inst(spread_bps=2.0), 10000.0)
        r = ex.run(br, Once(ex.SELL, 1.0, at=0, stop=100.2), p)
        txt = ex.compare_to_vectorized(r, 20.0, 2.0)
        self.assertIn("gap-through assumption alone", txt)
        self.assertIn("1 of 1 stops gapped", txt)

    def test_comparison_says_so_when_nothing_gapped(self):
        br = ex.BacktestBroker(inst(spread_bps=2.0), 10000.0)
        r = ex.run(br, Once(ex.SELL, 1.0, at=0), np.full(8, 100.0))
        self.assertIn("no stop gapped", ex.compare_to_vectorized(r, 20.0, 2.0))

    def test_comparison_handles_no_trades(self):
        self.assertIn("No closed trades", ex.compare_to_vectorized(ex.Result(), 20.0, 2.0))


if __name__ == "__main__":
    unittest.main()

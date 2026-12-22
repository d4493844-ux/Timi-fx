import math
import os
import sys
import unittest
from unittest import mock

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import contract_scan as cs, payoff as pf  # noqa: E402


def boomlike(n=400000, every=500, spike_bps=30.0, spike_sd=6.0, quiet_sd_bps=0.02, seed=5, start=6000.0):
    """Boom 500 as specified: a rare up spike, and a downward drift sized to make the mean exactly zero."""
    rng = np.random.default_rng(seed)
    sp = rng.random(n) < 1.0 / every
    jump = rng.normal(spike_bps, spike_sd, n) / 1e4
    quiet = -spike_bps / every / 1e4 + rng.normal(0, quiet_sd_bps / 1e4, n)
    return start * np.exp(np.cumsum(np.where(sp, jump, quiet)))


def pure_diffusion(n=400000, vol=0.757, tick_sec=1.0, seed=6, start=6000.0):
    per = vol * math.sqrt(tick_sec / pf.YEAR_SECONDS)
    return start * np.exp(np.cumsum(np.random.default_rng(seed).normal(-0.5 * per * per, per, n)))


class FitJump(unittest.TestCase):
    def test_recovers_the_planted_parameters(self):
        j = cs.fit_jump(boomlike(every=500, spike_bps=30.0))
        self.assertAlmostEqual(j["every"], 500, delta=60)
        self.assertAlmostEqual(j["spike_mean_bps"], 30.0, delta=1.5)
        self.assertEqual(j["spike_sign"], 1)
        self.assertLess(j["drift_bps"], 0.0)                     # drift opposes the spike

    def test_the_measured_mean_is_zero_as_the_design_requires(self):
        j = cs.fit_jump(boomlike())
        self.assertAlmostEqual(j["gross_mean_bps"], 0.0, delta=0.05)

    def test_drift_times_rate_cancels_the_spike(self):
        j = cs.fit_jump(boomlike())
        from_spikes = j["rate"] * j["spike_mean_bps"]
        from_drift = (1 - j["rate"]) * j["drift_bps"]
        self.assertAlmostEqual(from_spikes + from_drift, 0.0, delta=0.05)

    def test_a_crash_shape_is_detected_as_downward(self):
        self.assertEqual(cs.fit_jump(boomlike(spike_bps=-30.0))["spike_sign"], -1)

    def test_refuses_when_there_are_too_few_spikes(self):
        with self.assertRaises(ValueError):
            cs.fit_jump(boomlike(n=4000, every=500))


class MatchedVariance(unittest.TestCase):
    def test_the_two_models_carry_the_same_variance(self):
        """The models must differ only in SHAPE. If their variances differ the comparison is meaningless."""
        j = cs.fit_jump(boomlike())
        vol = cs.matched_vol(j, 1.0)
        per = vol * math.sqrt(1.0 / pf.YEAR_SECONDS)
        measured = math.sqrt(j["rate"] * (j["spike_mean_bps"] ** 2 + j["spike_sd_bps"] ** 2)
                             + (1 - j["rate"]) * (j["drift_bps"] ** 2 + j["quiet_sd_bps"] ** 2)) / 1e4
        self.assertAlmostEqual(per, measured, delta=measured * 0.01)

    def test_a_real_diffusion_gives_back_its_own_volatility(self):
        p = pure_diffusion(vol=0.757)
        r = np.diff(p) / p[:-1]
        j = {"rate": 0.0, "spike_mean_bps": 0.0, "spike_sd_bps": 0.0,
             "drift_bps": float(r.mean() * 1e4), "quiet_sd_bps": float(r.std(ddof=1) * 1e4)}
        self.assertAlmostEqual(cs.matched_vol(j, 1.0), 0.757, delta=0.02)


class ModelsAgreeWhereTheyShould(unittest.TestCase):
    def test_both_models_match_on_an_actual_diffusion(self):
        p = pure_diffusion()
        r = np.diff(p) / p[:-1]
        j = {"rate": 1e-12, "spike_mean_bps": 0.0, "spike_sd_bps": 1e-9,
             "drift_bps": float(r.mean() * 1e4), "quiet_sd_bps": float(r.std(ddof=1) * 1e4)}
        c = cs.compare_models(j, 300, 25.0, 1.0, sims=20000)
        for k, g in c["gaps"].items():
            self.assertLess(abs(g), 0.03, f"{k} differs by {g:+.3f} on a pure diffusion")

    def test_a_far_barrier_is_unreachable_under_both(self):
        j = cs.fit_jump(boomlike())
        c = cs.compare_models(j, 60, 500.0, 1.0, sims=10000)
        self.assertLess(c["jump"]["p_touch_up"], 0.01)
        self.assertLess(c["diffusion"]["p_touch_up"], 0.01)


class ModelsDisagreeWhereItMatters(unittest.TestCase):
    def setUp(self):
        self.j = cs.fit_jump(boomlike())

    def test_rise_fall_on_a_jump_process_is_nothing_like_a_coin_flip(self):
        """The headline: over 60 ticks you expect 0.12 spikes, so the price usually just drifts down."""
        c = cs.compare_models(self.j, 60, 25.0, 1.0, sims=20000)
        self.assertLess(c["jump"]["p_higher"], 0.2)
        self.assertAlmostEqual(c["diffusion"]["p_higher"], 0.5, delta=0.03)
        self.assertLess(c["gaps"]["p_higher"], -0.3)

    def test_the_asymmetry_shrinks_as_more_spikes_fit_in_the_window(self):
        short = cs.compare_models(self.j, 60, 25.0, 1.0, sims=20000)["jump"]["p_higher"]
        long = cs.compare_models(self.j, 2000, 25.0, 1.0, sims=20000)["jump"]["p_higher"]
        self.assertLess(short, long)
        self.assertGreater(long, 0.3)

    def test_touch_probabilities_diverge_most_near_one_spike_size(self):
        near = cs.compare_models(self.j, 300, 10.0, 1.0, sims=20000)
        far = cs.compare_models(self.j, 300, 200.0, 1.0, sims=20000)
        self.assertGreater(abs(near["gaps"]["p_touch_up"]), abs(far["gaps"]["p_touch_up"]))

    def test_a_downward_touch_is_near_impossible_but_a_diffusion_thinks_otherwise(self):
        c = cs.compare_models(self.j, 60, 25.0, 1.0, sims=20000)
        self.assertLess(c["jump"]["p_touch_down"], 0.01)         # drift is 0.06 bps a tick: it cannot reach
        self.assertGreater(c["diffusion"]["p_touch_down"], 0.005)

    def test_fair_payouts_differ_enough_to_matter(self):
        c = cs.compare_models(self.j, 60, 25.0, 1.0, sims=20000)
        jp = pf.fair_payout(c["jump"]["p_higher"])
        df = pf.fair_payout(c["diffusion"]["p_higher"])
        self.assertGreater(jp / df, 3.0)                         # a Rise contract is worth several times more


class Report(unittest.TestCase):
    def test_it_flags_the_disagreements_and_states_its_own_error(self):
        j = cs.fit_jump(boomlike())
        rows = [cs.compare_models(j, t, b, 1.0, 8000) for t in (60, 300) for b in (10, 25)]
        txt = cs.format_models(rows, j, "BOOM500")
        self.assertIn("WHERE THE MODELS DISAGREE MOST", txt)
        self.assertIn("no view on direction", txt)
        self.assertIn("sampling error", txt)

    def test_it_says_so_when_the_models_agree(self):
        p = pure_diffusion()
        r = np.diff(p) / p[:-1]
        j = {"rate": 1e-12, "spike_mean_bps": 0.0, "spike_sd_bps": 1e-9, "ticks": len(r), "spikes": 0,
             "every": float("inf"), "drift_bps": float(r.mean() * 1e4),
             "quiet_sd_bps": float(r.std(ddof=1) * 1e4), "gross_mean_bps": float(r.mean() * 1e4)}
        rows = [cs.compare_models(j, 300, 50.0, 1.0, 8000)]
        self.assertIn("agree everywhere tested", cs.format_models(rows, j, "R_100"))

    def test_contract_menu_groups_by_category(self):
        rows = [{"contract_category_display": "Touch/No Touch", "contract_display": "Touch",
                 "min_contract_duration": "15s", "max_contract_duration": "1d", "barrier_category": "euro_atm"},
                {"contract_category_display": "Up/Down", "contract_display": "Rise",
                 "min_contract_duration": "1t", "max_contract_duration": "1d"}]
        txt = cs.format_contracts(rows, "BOOM500")
        self.assertIn("Touch/No Touch", txt)
        self.assertIn("Up/Down", txt)
        self.assertIn("where a jump process and a", txt)


class Diagnostics(unittest.TestCase):
    """The failure that prompted this: a generic "check the code" message that hid the real API error."""

    def test_every_variant_and_gateway_is_reported_on_failure(self):
        calls = []

        def boom(req, url, timeout=25):
            calls.append((url, tuple(sorted(req))))
            raise RuntimeError("InvalidSymbol: symbol stpRNG is invalid")

        real = cs.api
        cs.api = boom
        try:
            with self.assertRaises(RuntimeError) as c:
                cs.list_contracts("stpRNG", verbose=False)
        finally:
            cs.api = real
        msg = str(c.exception)
        self.assertIn("InvalidSymbol", msg)                       # the real error survives
        self.assertIn("symbols.py", msg)                          # and the next step is named
        # InvalidSymbol is a CONTENT objection: this gateway understood the request, so no further shape
        # is tried on it. Other gateways still are, because one may carry a symbol another does not.
        self.assertGreater(len({u for u, _ in calls}), 1)         # fanned out across gateways
        for url in {u for u, _ in calls}:
            self.assertEqual(sum(1 for u, _ in calls if u == url), 1, f"retried shapes on {url}")

    def test_the_first_shape_that_works_is_used(self):
        def picky(req, url, timeout=25):
            if "product_type" not in req:
                raise RuntimeError("UnknownField")
            return {"contracts_for": {"available": [{"contract_category_display": "Up/Down",
                                                     "contract_display": "Rise"}]}}

        real = cs.api
        cs.api = picky
        try:
            rows = cs.list_contracts("stpRNG", verbose=False)
        finally:
            cs.api = real
        self.assertEqual(len(rows), 1)

    def test_a_reply_with_no_list_is_called_a_shape_change_not_a_bad_symbol(self):
        real = cs.api
        cs.api = lambda req, url, timeout=25: {"contracts_for": {"close": 1, "open": 1}, "msg_type": "x"}
        try:
            with self.assertRaises(RuntimeError) as c:
                cs.list_contracts("stpRNG", verbose=False)
        finally:
            cs.api = real
        self.assertIn("response-shape change", str(c.exception))
        self.assertIn("body keys", str(c.exception))

    def test_more_than_one_gateway_is_configured(self):
        self.assertGreaterEqual(len(cs.GATEWAYS), 2)
        self.assertTrue(all(u.startswith("wss://") for u in cs.GATEWAYS))


if __name__ == "__main__":
    unittest.main()


class LiveQuotes(unittest.TestCase):
    """The deciding test: an unreachable barrier is only an edge if Deriv will quote it."""

    def _rows(self, quoted, multiple=1.0):
        return [{"symbol": "stpRNG2", "ticks": 60, "barrier_bps": 25.0, "side": "NOTOUCH",
                 "quoted": quoted, "payout": multiple, "ask": 1.0, "multiple": multiple,
                 "why": "InputValidationFailed: barrier", "tried": []}]

    def test_a_refusal_closes_the_line_in_plain_words(self):
        txt = cs.format_quotes(self._rows(False), {(60, 25.0): True})
        self.assertIn("quoted none of the 1 unreachable", txt)
        self.assertIn("a certainty you", txt)
        self.assertNotIn("RISKLESS", txt)

    def test_a_quote_above_certainty_is_called_riskless(self):
        txt = cs.format_quotes(self._rows(True, 1.0300), {(60, 25.0): True})
        self.assertIn("RISKLESS PROFIT", txt)
        self.assertIn("1.0300", txt)

    def test_it_demands_one_settled_trade_before_believing_a_quote(self):
        txt = cs.format_quotes(self._rows(True, 1.05), {(60, 25.0): True})
        self.assertIn("A quote is not a fill", txt)

    def test_a_certainty_priced_at_certainty_pays_nothing(self):
        txt = cs.format_quotes(self._rows(True, 1.0), {(60, 25.0): True})
        self.assertIn("none above 1.0000", txt)
        self.assertNotIn("RISKLESS PROFIT", txt)

    def test_a_reachable_barrier_is_not_called_riskless(self):
        txt = cs.format_quotes(self._rows(True, 1.40), {(60, 25.0): False})
        self.assertIn("reachable, ordinary bet", txt)
        self.assertNotIn("RISKLESS PROFIT", txt)

    def test_the_barrier_offset_comes_from_spot_and_bps(self):
        sent = []

        def fake(req, url, timeout=25):
            sent.append(req)
            return {"proposal": {"payout": 1.02, "ask_price": 1.0, "longcode": "x"}}

        with mock.patch.object(cs, "api", fake):
            r = cs.quote_barrier("stpRNG2", 60, 25.0, spot=10000.0, verbose=False)
        self.assertAlmostEqual(r["offset"], 25.0, places=6)      # 25 bps of 10000
        self.assertEqual(sent[0]["duration"], 60)
        self.assertEqual(sent[0]["duration_unit"], "t")
        self.assertEqual(sent[0]["contract_type"], "NOTOUCH")
        self.assertAlmostEqual(r["multiple"], 1.02, places=6)

    def test_a_refusal_keeps_the_api_reason(self):
        def fake(req, url, timeout=25):
            raise RuntimeError("ContractCreationFailure: barrier is outside the allowed range")

        with mock.patch.object(cs, "api", fake):
            r = cs.quote_barrier("stpRNG2", 60, 25.0, spot=10000.0, verbose=False)
        self.assertFalse(r["quoted"])
        self.assertIn("outside the allowed range", r["why"])

    def test_more_than_one_request_shape_is_tried(self):
        shapes = []

        def fake(req, url, timeout=25):
            shapes.append("underlying_symbol" in req)
            raise RuntimeError("InvalidSymbol: no")

        with mock.patch.object(cs, "api", fake):
            cs.quote_barrier("stpRNG2", 60, 25.0, spot=1.0, verbose=False)
        self.assertTrue(any(shapes))

    def test_spot_reads_either_reply_shape(self):
        for reply, want in (({"tick": {"quote": 7307.4}}, 7307.4),
                            ({"history": {"prices": [1.0, 2.0, 9.5]}}, 9.5)):
            with mock.patch.object(cs, "api", lambda req, url, timeout=25, _r=reply: _r):
                self.assertAlmostEqual(cs.spot_price("stpRNG2"), want, places=6)


class ErrorPriority(unittest.TestCase):
    """A refused connection says nothing about the request; an API error says everything. Reporting the
    last attempt buried a duration refusal under an HTTP 520 and a line was closed on it."""

    def test_an_api_error_beats_a_transport_failure(self):
        tried = ["api: TradingDurationNotAllowed: Trading is not offered for this duration.",
                 "ws: server rejected WebSocket connection: HTTP 520",
                 "bin: server rejected WebSocket connection: HTTP 520"]
        self.assertIn("duration", cs.best_error(tried).lower())
        self.assertNotIn("520", cs.best_error(tried))

    def test_transport_only_still_returns_something(self):
        self.assertIn("520", cs.best_error(["a: server rejected WebSocket connection: HTTP 520"]))

    def test_the_first_real_error_wins_over_a_later_one(self):
        tried = ["a: server rejected WebSocket connection: HTTP 520",
                 "b: InputValidationFailed: symbol",
                 "c: SomethingElse: nope"]
        self.assertIn("InputValidationFailed", cs.best_error(tried))

    def test_a_duration_refusal_is_not_reported_as_a_closed_line(self):
        rows = [{"ticks": 60, "barrier_bps": 25.0, "quoted": False,
                 "why": "TradingDurationNotAllowed: Trading is not offered for this duration."}]
        txt = cs.format_quotes(rows, {(60, 25.0): True})
        self.assertIn("NOT AN ANSWER", txt)
        self.assertIn("refused the DURATION, not the barrier", txt)
        self.assertNotIn("That closes this line", txt)

    def test_transport_failure_is_reported_as_no_answer(self):
        rows = [{"ticks": 60, "barrier_bps": 25.0, "quoted": False,
                 "why": "server rejected WebSocket connection: HTTP 520"}]
        txt = cs.format_quotes(rows, {(60, 25.0): True})
        self.assertIn("NO ANSWER", txt)
        self.assertNotIn("That closes this line", txt)

    def test_a_genuine_barrier_refusal_does_close_the_line(self):
        rows = [{"ticks": 60, "barrier_bps": 25.0, "quoted": False,
                 "why": "BarrierOutOfRange: barrier is outside the allowed range"}]
        txt = cs.format_quotes(rows, {(60, 25.0): True})
        self.assertIn("That closes this line", txt)
        self.assertIn("outside the allowed range", txt)

    def test_classify_separates_the_four_objections(self):
        self.assertEqual(cs.classify("TradingDurationNotAllowed: not offered for this duration"), "duration")
        self.assertEqual(cs.classify("BarrierOutOfRange: barrier too far"), "barrier")
        self.assertEqual(cs.classify("InputValidationFailed: symbol, underlying_symbol"), "symbol")
        self.assertEqual(cs.classify("server rejected WebSocket connection: HTTP 520"), "unreachable")

    def test_underlying_symbol_is_tried_first(self):
        seen = []

        def fake(req, url, timeout=25):
            seen.append("underlying_symbol" in req)
            raise RuntimeError("TradingDurationNotAllowed: nope")

        with mock.patch.object(cs, "api", fake):
            cs.quote_barrier("stpRNG2", 60, 25.0, spot=1.0, verbose=False)
        self.assertTrue(seen[0])


class Offers(unittest.TestCase):
    def test_only_short_tick_durations_are_reported_offered(self):
        def fake(req, url, timeout=25):
            if req["duration_unit"] == "t" and req["duration"] <= 10:
                return {"proposal": {"payout": 1.01, "ask_price": 1.0}}
            raise RuntimeError("TradingDurationNotAllowed: not offered for this duration")

        with mock.patch.object(cs, "api", fake):
            durs = cs.probe_offers("stpRNG2", 10000.0, verbose=False)
        ok = [d for d in durs if d["ok"]]
        self.assertTrue(all(d["unit"] == "t" and d["n"] <= 10 for d in ok))
        self.assertTrue(any(d["problem"] == "duration" for d in durs if not d["ok"]))

    def test_an_offered_unreachable_barrier_above_one_is_called_out(self):
        durs = [{"n": 10, "unit": "t", "ok": True, "why": "", "problem": "", "multiple": 1.0}]
        bars = [{"barrier_bps": 1.0, "ok": True, "why": "", "problem": "", "multiple": 1.2},
                {"barrier_bps": 25.0, "ok": True, "why": "", "problem": "", "multiple": 1.03}]
        txt = cs.format_offers("stpRNG2", 0.1765, durs, bars, (10, "t"))
        self.assertIn("QUOTED AND UNREACHABLE", txt)
        self.assertIn("A quote is not a fill", txt)

    def test_when_every_offered_barrier_is_reachable_it_says_so(self):
        durs = [{"n": 10, "unit": "t", "ok": True, "why": "", "problem": "", "multiple": 1.0}]
        bars = [{"barrier_bps": 0.5, "ok": True, "why": "", "problem": "", "multiple": 1.1},
                {"barrier_bps": 25.0, "ok": False, "why": "BarrierOutOfRange", "problem": "barrier"}]
        txt = cs.format_offers("stpRNG2", 0.1765, durs, bars, (10, "t"))
        self.assertIn("exist in the arithmetic but not on the menu", txt)
        self.assertNotIn("QUOTED AND UNREACHABLE", txt)

    def test_an_explicit_contract_type_objection_is_named(self):
        why = "ContractTypeNotAvailable: not offered"
        self.assertEqual(cs.classify(why), "contract type")      # the realistic classification
        durs = [{"n": 1, "unit": "t", "ok": False, "why": why, "problem": cs.classify(why)}]
        txt = cs.format_offers("stpRNG2", 0.1765, durs, None, None)
        self.assertIn("No duration was accepted", txt)
        self.assertIn("contract type itself: it is not offered", txt)

    def test_all_unreachable_gateways_says_nothing_was_tested(self):
        durs = [{"n": 1, "unit": "t", "ok": False, "why": "HTTP 520", "problem": "unreachable"}]
        txt = cs.format_offers("stpRNG2", 0.1765, durs, None, None)
        self.assertIn("nothing was tested", txt)

    def test_the_reach_limit_is_shown_against_the_step_size(self):
        durs = [{"n": 10, "unit": "t", "ok": True, "why": "", "problem": "", "multiple": 1.0}]
        bars = [{"barrier_bps": 1.0, "ok": True, "why": "", "problem": "", "multiple": 1.2}]
        txt = cs.format_offers("stpRNG2", 0.1765, durs, bars, (10, "t"))
        self.assertIn("1.765 bps", txt)


class EveryDurationRefused(unittest.TestCase):
    """Deriv answers "TradingDurationNotAllowed" even when the real answer is that the contract does not
    exist on the symbol. The pattern says what the label does not."""

    def _durs(self, problem="duration"):
        out = []
        for n, u in [(1, "t"), (5, "t"), (10, "t"), (60, "t"), (60, "s"), (5, "m"), (1, "h")]:
            out.append({"n": n, "unit": u, "ok": False, "why": "TradingDurationNotAllowed",
                        "problem": problem})
        return out

    def test_every_duration_refused_means_the_contract_is_absent(self):
        txt = cs.format_offers("stpRNG2", 0.1765, self._durs(), None, None)
        self.assertIn("NOT OFFERED ON THIS SYMBOL", txt)
        self.assertIn("reporting it under the wrong label", txt)

    def test_it_does_not_say_that_when_only_ticks_were_tried(self):
        durs = [{"n": n, "unit": "t", "ok": False, "why": "x", "problem": "duration"} for n in (1, 5, 10)]
        self.assertNotIn("NOT OFFERED ON THIS SYMBOL", cs.format_offers("x", 0.1, durs, None, None))

    def test_a_single_accepted_duration_stops_that_conclusion(self):
        durs = self._durs()
        durs[1]["ok"] = True
        durs[1]["problem"] = ""
        self.assertNotIn("NOT OFFERED ON THIS SYMBOL", cs.format_offers("x", 0.1, durs, None, None))

    def test_all_unreachable_is_still_reported_as_untested(self):
        txt = cs.format_offers("x", 0.1, self._durs("unreachable"), None, None)
        self.assertIn("nothing was tested", txt)
        self.assertNotIn("NOT OFFERED ON THIS SYMBOL", txt)

    def test_a_dead_gateway_is_dialled_once_and_then_skipped(self):
        cs._DEAD.clear()
        calls = []

        def fake(req, url, timeout=25):
            calls.append(url)
            if "binaryws" in url or "ws.derivws" in url:
                raise RuntimeError("server rejected WebSocket connection: HTTP 520")
            raise RuntimeError("TradingDurationNotAllowed: nope")

        with mock.patch.object(cs, "api", fake):
            for _ in range(3):
                cs.try_api([{"a": 1}, {"b": 2}], verbose=False)
        dead_calls = [u for u in calls if "binaryws" in u or "ws.derivws" in u]
        self.assertLessEqual(len(dead_calls), 2, f"re-dialled dead gateways {len(dead_calls)} times")
        cs._DEAD.clear()


class BarrierRounding(unittest.TestCase):
    def test_the_offset_is_sent_with_two_decimals(self):
        sent = []

        def fake(req, url, timeout=25):
            sent.append(req["barrier"])
            return {"proposal": {"payout": 1.0, "ask_price": 0.5}}

        with mock.patch.object(cs, "api", fake):
            cs.quote_barrier("R_100", 5, 2.527, spot=1234.56, verbose=False)
        self.assertRegex(sent[0], r"^\+\d+\.\d{2}$")

    def test_the_realised_barrier_is_reported_back(self):
        with mock.patch.object(cs, "api", lambda req, url, timeout=25:
                               {"proposal": {"payout": 1.0, "ask_price": 0.5}}):
            r = cs.quote_barrier("R_100", 5, 2.527, spot=1234.56, verbose=False)
        self.assertAlmostEqual(r["offset"], round(r["offset_wanted"], 2), places=9)
        self.assertAlmostEqual(r["barrier_bps_used"], r["offset"] / 1234.56 * 1e4, places=9)
        self.assertNotAlmostEqual(r["barrier_bps_used"], r["barrier_bps"], places=6)

    def test_an_offset_rounding_to_zero_is_bumped_to_the_smallest_tick(self):
        with mock.patch.object(cs, "api", lambda req, url, timeout=25:
                               {"proposal": {"payout": 1.0, "ask_price": 0.5}}):
            r = cs.quote_barrier("R_100", 5, 0.0001, spot=1.0, verbose=False)
        self.assertAlmostEqual(r["offset"], 0.01, places=9)


class ShapeVersusContent(unittest.TestCase):
    """Two kinds of no. A validation failure means the shape was not understood; anything else means it
    was, and the objection is to the contents, so further shapes only make noise."""

    def test_a_content_objection_stops_further_shapes_on_that_gateway(self):
        tries = []

        def fake(req, url, timeout=25):
            tries.append(sorted(req))
            raise RuntimeError("ContractBuyValidationError: barrier has too many decimals")

        cs._DEAD.clear()
        with mock.patch.object(cs, "api", fake):
            msg, tried = cs.try_api([{"a": 1}, {"b": 2}, {"c": 3}], urls=["wss://x/y"], verbose=False)
        self.assertIsNone(msg)
        self.assertEqual(len(tries), 1, "should not try another shape after a content objection")
        self.assertIn("decimals", tried[0])

    def test_it_still_moves_on_to_the_next_gateway(self):
        hosts = []

        def fake(req, url, timeout=25):
            hosts.append(url)
            raise RuntimeError("ContractBuyValidationError: barrier too near")

        cs._DEAD.clear()
        with mock.patch.object(cs, "api", fake):
            cs.try_api([{"a": 1}, {"b": 2}], urls=["wss://x/1", "wss://y/2"], verbose=False)
        self.assertEqual(len(hosts), 2, "one shape each, both gateways")

    def test_a_shape_rejection_does_try_the_next_shape(self):
        tries = []

        def fake(req, url, timeout=25):
            tries.append(sorted(req))
            raise RuntimeError("InputValidationFailed: Input validation failed: symbol")

        cs._DEAD.clear()
        with mock.patch.object(cs, "api", fake):
            cs.try_api([{"a": 1}, {"b": 2}, {"c": 3}], urls=["wss://x/y"], verbose=False)
        self.assertEqual(len(tries), 3)

    def test_shape_understood_separates_the_two(self):
        self.assertFalse(cs.shape_understood("InputValidationFailed: symbol, underlying_symbol"))
        self.assertFalse(cs.shape_understood("server rejected WebSocket connection: HTTP 520"))
        self.assertTrue(cs.shape_understood("ContractBuyValidationError: barrier too near"))
        self.assertTrue(cs.shape_understood("TradingDurationNotAllowed: nope"))

    def test_the_two_barrier_objections_are_classified_apart(self):
        self.assertEqual(cs.classify("ContractBuyValidationError: The barrier offset can not have more "
                                     "than 2.0 decimals"), "barrier decimals")
        self.assertEqual(cs.classify("ContractBuyValidationError: Barrier must be at least "
                                     "[plural,_1,%d pip,%d pips]"), "barrier too near")

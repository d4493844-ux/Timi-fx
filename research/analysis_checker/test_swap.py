import os
import sys
import tempfile
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import swap_audit as sa  # noqa: E402


class Decompose(unittest.TestCase):
    def test_it_inverts_the_broker_model_exactly(self):
        """Build swaps from a known X and m, then check the arithmetic recovers both."""
        for X, m in ((10.0, 3.0), (1.5, 2.8), (0.0, 1.0), (25.0, 4.2)):
            d = sa.decompose(X - m, -X - m)
            self.assertAlmostEqual(d["differential_pts"], X, places=9)
            self.assertAlmostEqual(d["markup_pts"], m, places=9)

    def test_the_published_audjpy_row(self):
        d = sa.decompose(7.61, -14.09)
        self.assertAlmostEqual(d["differential_pts"], 10.85, places=9)
        self.assertAlmostEqual(d["markup_pts"], 3.24, places=9)
        self.assertAlmostEqual(d["keep_share"], 7.61 / 10.85, places=9)
        self.assertEqual(d["receiving_side"], "long")
        self.assertFalse(d["both_sides_pay"])

    def test_the_published_audusd_row_has_no_receiving_side(self):
        d = sa.decompose(-1.22, -4.30)
        self.assertTrue(d["both_sides_pay"])
        self.assertIsNone(d["receiving_side"])
        self.assertGreater(d["markup_pts"], d["differential_pts"])

    def test_a_short_side_premium_is_found_too(self):
        d = sa.decompose(-14.0, 7.5)
        self.assertEqual(d["receiving_side"], "short")
        self.assertLess(d["differential_pts"], 0)

    def test_both_sides_paying_is_exactly_markup_over_differential(self):
        for X in (0.5, 1.0, 2.0, 3.0, 5.0):
            m = 2.76
            d = sa.decompose(X - m, -X - m)
            self.assertEqual(d["both_sides_pay"], m >= X)


class Classify(unittest.TestCase):
    def test_the_three_verdicts(self):
        self.assertEqual(sa.classify(sa.decompose(7.61, -14.09))[0], "VIABLE")
        self.assertEqual(sa.classify(sa.decompose(-1.22, -4.30))[0], "UNVIABLE")
        self.assertEqual(sa.classify(sa.decompose(1.0, -7.0))[0], "MARGINAL")   # keeps 25%

    def test_the_threshold_is_respected(self):
        d = sa.decompose(3.0, -9.0)                                             # keeps 50%
        self.assertEqual(sa.classify(d, min_keep=0.4)[0], "VIABLE")
        self.assertEqual(sa.classify(d, min_keep=0.6)[0], "MARGINAL")

    def test_the_reason_names_the_receiving_side(self):
        self.assertIn("long side", sa.classify(sa.decompose(7.61, -14.09))[1])


class Annualise(unittest.TestCase):
    def test_it_matches_derivs_own_worked_example(self):
        """Deriv's calculator: 0.2 lots short AUDJPY, point size 0.001, short rate -12.92, JPY/USD 0.00681
        gives a charge of about USD 1.76 a night."""
        charge = 0.2 * 100000 * 0.001 * -12.92 * 0.00681
        self.assertAlmostEqual(abs(charge), 1.76, delta=0.02)

    def test_signs_and_scaling(self):
        d = sa.decompose(7.61, -14.09)
        a = sa.annualise(d, 0.001, 100000.0, 0.65, 0.00681)
        self.assertGreater(a["long_pct_yr"], 0.0)
        self.assertLess(a["short_pct_yr"], 0.0)
        self.assertAlmostEqual(a["notional_usd"], 65000.0, places=6)
        b = sa.annualise(d, 0.001, 200000.0, 0.65, 0.00681)
        self.assertAlmostEqual(a["long_pct_yr"], b["long_pct_yr"], places=9)   # scale-free in contract size

    def test_zero_notional_is_handled(self):
        self.assertEqual(sa.annualise(sa.decompose(5.0, -5.0), 0.001, 0.0, 1.0, 1.0), {})


class AnnualisedMarkup(unittest.TestCase):
    """The markup in points is not comparable between pairs, because JPY crosses use a different point size.
    In percent a year it is, and that is what makes the rule usable."""

    PRICES = {"AUDJPY": {"point_size": 0.001, "base_usd": 0.65, "quote_usd": 0.0065},
              "AUDUSD": {"point_size": 0.00001, "base_usd": 0.65, "quote_usd": 1.0}}

    def test_markup_is_similar_across_pairs_once_annualised(self):
        rows = sa.audit({k: sa.SEED[k] for k in self.PRICES}, self.PRICES)
        mk = [r["markup_pct_yr"] for r in sa.audit(sa.SEED, self._all_prices())]
        mk = [r for r in mk]
        self.assertTrue(all(0.5 < x < 3.0 for x in mk), mk)
        self.assertLess(max(mk) - min(mk), 1.2)

    # approximate quote-currency-into-USD rates; a wrong one here shows up as a wrong annual figure,
    # which is exactly what the implied-vs-policy check is for
    QUOTE_USD = {"CAD": 0.715, "CHF": 1.25, "JPY": 0.0065, "NZD": 0.58, "SGD": 0.775, "USD": 1.0}

    def _all_prices(self):
        return {k: {"point_size": sa.PIP.get(sa.split_pair(k)[1], sa.PIP["DEFAULT"]),
                    "base_usd": 0.65, "quote_usd": self.QUOTE_USD[sa.split_pair(k)[1]]} for k in sa.SEED}

    def test_the_implied_differential_tracks_the_policy_gap(self):
        """The model's own check: implied minus policy should be a small consistent offset, not noise."""
        rows = sa.audit(sa.SEED, self._all_prices())
        diffs = [r["implied_vs_policy"] for r in rows if "implied_vs_policy" in r]
        self.assertEqual(len(diffs), 6)
        self.assertTrue(all(d > 0 for d in diffs), diffs)      # consistently one-signed, not scattered
        self.assertLess(max(diffs) - min(diffs), 1.5)

    def test_a_wrong_conversion_rate_shows_up_in_that_check(self):
        """A mistyped quote rate must break the policy cross-check rather than pass silently."""
        bad = self._all_prices()
        bad["AUDCHF"]["quote_usd"] = 0.75                  # CHF is about 1.25, not 0.75
        diffs = [r["implied_vs_policy"] for r in sa.audit(sa.SEED, bad) if "implied_vs_policy" in r]
        self.assertFalse(all(d > 0 for d in diffs))

    def test_long_and_short_annual_figures_bracket_the_differential(self):
        r = sa.audit({"AUDJPY": sa.SEED["AUDJPY"]}, self.PRICES)[0]
        self.assertLess(r["long_pct_yr"], r["differential_pct_yr"])
        self.assertGreater(r["short_pct_yr"] * -1, r["differential_pct_yr"])
        self.assertAlmostEqual(r["long_pct_yr"] + r["markup_pct_yr"], r["differential_pct_yr"], places=6)

    def test_report_states_the_rule_in_percent(self):
        txt = sa.format_audit(sa.audit({k: sa.SEED[k] for k in self.PRICES}, self.PRICES))
        self.assertIn("markup in comparable units", txt)
        self.assertIn("near-zero-rate currency", txt)

    def test_jpy_point_size_is_not_applied_to_other_crosses(self):
        self.assertEqual(sa.PIP.get("JPY"), 0.001)
        self.assertEqual(sa.PIP["DEFAULT"], 0.00001)
        self.assertNotEqual(sa.PIP.get("CHF", sa.PIP["DEFAULT"]), sa.PIP["JPY"])


class PairsAndPolicy(unittest.TestCase):
    def test_pair_splitting_handles_suffixes(self):
        self.assertEqual(sa.split_pair("AUDJPY"), ("AUD", "JPY"))
        self.assertEqual(sa.split_pair("AUDCADmicro"), ("AUD", "CAD"))
        self.assertEqual(sa.split_pair("audusd"), ("AUD", "USD"))

    def test_policy_gap_direction(self):
        self.assertAlmostEqual(sa.policy_gap("AUDJPY"),
                               sa.POLICY_RATE["AUD"] - sa.POLICY_RATE["JPY"], places=9)
        self.assertIsNone(sa.policy_gap("XXXYYY"))

    def test_audusd_dies_because_the_rates_are_close(self):
        """The finding, stated as a test: a small rate gap is what kills a pair, not the broker being unusual."""
        gap = abs(sa.policy_gap("AUDUSD"))
        self.assertLess(gap, 1.0)
        self.assertTrue(sa.decompose(*sa.SEED["AUDUSD"][:2])["both_sides_pay"])
        self.assertGreater(abs(sa.policy_gap("AUDJPY")), gap)
        self.assertFalse(sa.decompose(*sa.SEED["AUDJPY"][:2])["both_sides_pay"])


class TableAndReport(unittest.TestCase):
    def test_parses_commas_tabs_and_pipes(self):
        p = os.path.join(tempfile.mkdtemp(), "t.csv")
        with open(p, "w") as f:
            f.write("instrument,swap long,swap short\nAUDJPY,7.61,-14.09\nEURUSD\t-5.2\t1.1\n"
                    "GBPJPY|9.0|-15.0|100000\nheader junk\n")
        t = sa.parse_table(p)
        self.assertEqual(set(t), {"AUDJPY", "EURUSD", "GBPJPY"})
        self.assertEqual(t["AUDJPY"][:2], (7.61, -14.09))
        self.assertEqual(t["GBPJPY"][2], 100000.0)

    def test_an_empty_table_is_refused(self):
        p = os.path.join(tempfile.mkdtemp(), "e.csv")
        with open(p, "w") as f:
            f.write("nothing useful here\n")
        with self.assertRaises(SystemExit):
            sa.parse_table(p)

    def test_the_seed_audit_reproduces_the_published_numbers(self):
        rows = sa.audit(sa.SEED)
        self.assertEqual(len(rows), 6)
        by = {r["symbol"]: r for r in rows}
        self.assertEqual(by["AUDUSD"]["verdict"], "UNVIABLE")
        self.assertEqual(by["AUDJPY"]["verdict"], "VIABLE")
        self.assertAlmostEqual(by["AUDJPY"]["keep_share"], 0.7014, places=3)

    def test_the_markup_is_consistent_across_pairs(self):
        """What makes the finding a rule rather than a coincidence: one markup, many differentials."""
        m = [r["markup_pts"] for r in sa.audit(sa.SEED)]
        self.assertLess(max(m) - min(m), 2.0)
        self.assertTrue(all(2.0 < x < 5.0 for x in m))

    def test_report_states_the_verdict_and_the_tail_warning(self):
        txt = sa.format_audit(sa.audit(sa.SEED))
        self.assertIn("VERDICT ON EXPERIMENT 1", txt)
        self.assertIn("not a free return", txt)
        self.assertIn("triple", txt)

    def test_report_closes_the_experiment_when_nothing_is_viable(self):
        dead = {"EURUSD": (-2.0, -3.0, 100000, 0.0001), "USDCHF": (-1.0, -4.0, 100000, 0.0001)}
        txt = sa.format_audit(sa.audit(dead))
        self.assertIn("structurally unavailable", txt)
        self.assertIn("before writing any of it", txt)


if __name__ == "__main__":
    unittest.main()

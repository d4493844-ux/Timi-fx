# edge_gate: one kill-or-keep test for every trading idea

This copies the testing process from the edge_engine photo: many ideas go in, each faces the
same pass/fail gates, and only survivors become EAs.

## How to run (Codespace or any Linux/Mac terminal)
    bash research/edge_gate/get_data.sh                 # once: fetches free data, builds the cache
    cd research/edge_gate && python3 run_all.py         # runs all gates, writes reports/
    python3 catalog.py                                  # writes EA_CATALOG.md
    python3 sensitivity.py                              # nudges the survivor's settings
    python3 -m unittest test_edge_gate                  # quick self-checks

To test on Deriv's own prices instead: in MT5 open View > Symbols > Bars, pick the symbol and
M1 or M5, request the dates, press Export Bars, then
    python3 run_all.py --mt5 US100=us_tech_100.csv --mt5 XAUUSD=gold.csv

## The gates (fixed before any result; also in reports/gate_rules.json)
1. Development years (2005-2014): after Deriv spread and swap, a setting must make money per
   trade, clear luck (t 2 or more), win 10% more than it loses, make money in 6 of 10 years, and
   still make money with the spread 50% wider. Best surviving setting per idea goes on.
2. Held-back years (2015 to May 2020, run once): must make money again, clear luck after the
   correction for how many ideas got this far, beat 1,000 random trades of the same direction and
   length, and survive the wider spread.
3. Recent years from a second source (mid-2020 on: gold to Sep 2026, Nasdaq ETF QQQ to Aug 2025):
   must still make money.

## Files
- data.py: loads the price data (UTC) and builds 5-minute bars.
- costs.py: Deriv spread and swap. Put your own Ctrl+U numbers here.
- sessions.py: New York and London session times, swap-night counting.
- candidates.py: the ideas, each as the public papers describe them.
- gates.py: the pass rules, the luck correction, the random-trade Monte Carlo, the drawdown bootstrap.
- lifecycle.py: the prop-firm challenge vs funded model (the heatmap in the photo).
- run_all.py, catalog.py, sensitivity.py: run, list, and stress the results.
- reports/: results.json, gate_rules.json, trades of every idea that reached gate 2, lifecycle and sensitivity tables.
- EA_CATALOG.md: every idea, where it died or that it lived.
- ../../mt5/TIMI_IBS_US100.mq5: the EA for the one survivor.

## Data used in this run
- Oanda 1-minute prices, GitHub FutureSharks/financial-data: gold 2006-2020, Nasdaq 100 2005-2020,
  USDJPY built from EURJPY and EURUSD 2005-2020.
- Gold 1-minute 2020-2026, GitHub parshant65-lang/Gold-XAUUSD-1m-2020-2025-Historical-Data.
- QQQ 5-minute 2020-2025, GitHub Hugo966/qqq_etf_predictor (stand-in for US Tech 100 in the cash session).
Not Deriv's own feed. Results on Deriv's prices can differ a little.

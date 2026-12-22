# TIMI null engine v2

Answers one question: after costs, does this strategy beat random entries on data it was not tuned on?

It sits alongside the old `significance_suite.js` and `validate_pairs.py`. Nothing old was changed.

## Run it

    python3 research/null_engine/run.py demo
    python3 research/null_engine/run.py calibrate --series 100
    python3 research/null_engine/run.py csv ml/data/frxEURUSD.csv --strategy momentum --grid lb=5,10,20,60 --cost-bps 1
    python3 research/null_engine/run.py csv FILE --strategy ema_cross --grid fast=8 slow=21 --mode fixed
    python3 research/null_engine/test_null_engine.py

Needs numpy. `csv` mode reads the `close` column.

## What it reports

Basics first: trades, win rate, break-even win rate, payoff ratio, expectancy, profit factor, max drawdown, longest losing streak.

Then the evidence:

- Coin-flip comparison. Random entries with the same direction and holding time. If they do as well, there is no edge.
- Direction shuffle. Same trade windows, long and short labels shuffled.
- Bootstrap interval on expectancy, and profit by time third.
- Smallest edge per trade that this many trades could detect.

## Verdicts

| Verdict | Meaning |
|---|---|
| SUPPORTED | Profitable after costs, random-entry p <= 0.05, profit in at least 2 of 3 time thirds |
| PROMISING, NOT CONFIRMED | Profitable, but p is between 0.05 and 0.25 or profit sits in one stretch |
| NO BETTER THAN CHANCE | Profitable on paper, random entries do as well (p > 0.25) |
| NOT PROFITABLE | Average trade loses after costs |
| TOO FEW TRADES | Under 30 closed trades. Missing evidence, not evidence against |

Thresholds are constants at the top of `core.py`.

## Modes

- tuned (default): walk-forward. Parameters are chosen on past data only and judged on the next unseen window. Only the stitched out-of-sample trades are scored.
- fixed: judges one rule set. Valid only if the rules were not tuned on this same data.

Every strategy is checked for lookahead first. A strategy whose positions change when future bars are removed is rejected. Whole-series percentile filters, like the vol filters in `genome_clean.py`, fail this check.

## Calibration (200 synthetic series per row, 1500 bars, zero cost)

Share of series judged SUPPORTED. Row phi=0 is noise, so it is the false-alarm rate. Other rows have a planted momentum edge, so they are detection rates.

| phi | tuned + walk-forward | fixed rule, new verdict | fixed rule, old gate |
|---|---|---|---|
| 0.00 | 2% | 2% | 2% |
| 0.05 | 12% | 36% | 23% |
| 0.10 | 44% | 90% | 80% |
| 0.20 | 98% | 100% | 100% |

Small edges need many trades to see. That is a sample-size limit, not a threshold choice.

## Limits

- Fills are assumed at the signal bar close. Cost is a flat round-trip figure.
- Each trade is 1x notional. There is no position sizing.
- It judges the past. A pass is not a promise about the future.
- The old `backtest_trades.json` cannot be re-audited because it stores no prices, and its trades are on consecutive bars so they overlap.

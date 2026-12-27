# EA catalog

Every idea tested, where it stopped, and what it made per trade after Deriv's costs.
bp = basis points, 1 bp = 0.01% of the price. Gate rules: reports/gate_rules.json.

## gold_breakout on XAUUSD
Gold Asian-range breakout: trade the first break of the 00:00-07:00 London range during London morning.
- Status: **KILLED at gate 1** (development years). Best setting stop=opposite,exit=20:00: 1935 trades, 3.5 bp a trade, t 1.67.
- Why: profit not clear of luck (t 1.67).

## gold_breakout_hmm on XAUUSD
Same gold breakout, but only on days a two-state volatility model (HMM) says calm, or only says wild.
- Status: **KILLED at gate 2 (held-back years)**. Setting carried forward: stop=mid,exit=20:00,regime=low-vol.
- Development: 1238 trades, 3.7 bp a trade, t 2.12.
- Held-back 2015-2020: 1023 trades, -0.2 bp a trade, t -0.18, luck check after correction p 0.880, random-trade check p 0.266.
- Why it died: lost money on held-back years; not clear of luck after correction (p 0.880); random trades did as well (p 0.266); loses money with 50% wider spread.

## us100_overnight on US100
US Tech 100 overnight hold: buy at the 16:00 New York close, sell at the 09:30 open.
- Status: **KILLED at gate 1** (development years). Best setting skip_weekend: 1950 trades, 1.6 bp a trade, t 1.07.
- Why: profit not clear of luck (t 1.07); profit factor 1.07.

## overnight_reversal on US100
US Tech 100 overnight reversal: after a down day, hold overnight.
- Status: **KILLED at gate 1** (development years). Best setting down: 1169 trades, 2.5 bp a trade, t 1.17.
- Why: profit not clear of luck (t 1.17).

## ibs_reversion on US100
IBS reversion: buy at the close when the day closed near its low (IBS under 0.2), sell next close.
- Status: **ALIVE**. Setting carried forward: long_only.
- Development: 468 trades, 21.4 bp a trade, t 2.96.
- Held-back 2015-2020: 207 trades, 26.0 bp a trade, t 2.39, luck check after correction p 0.026, random-trade check p 0.014.
- Recent check (second source, mid-2020 on): 276 trades, 14.9 bp a trade, t 1.46.

## ibs_reversion on XAUUSD
IBS reversion: buy at the close when the day closed near its low (IBS under 0.2), sell next close.
- Status: **KILLED at gate 1** (development years). Best setting long_only: 356 trades, -10.7 bp a trade, t -1.32.
- Why: loses money after costs; profit not clear of luck (t -1.32); profit factor 0.81; made money in only 44% of years; loses money with 50% wider spread.

## ibs_reversion on USDJPY
IBS reversion: buy at the close when the day closed near its low (IBS under 0.2), sell next close.
- Status: **KILLED at gate 1** (development years). Best setting long_only: 401 trades, -3.3 bp a trade, t -0.88.
- Why: loses money after costs; profit not clear of luck (t -0.88); profit factor 0.89; made money in only 40% of years; loses money with 50% wider spread.

## vwap_trend on US100
VWAP trend: in the US session be long above the day's VWAP and short below it.
- Status: **KILLED at gate 1** (development years). Best setting every_15min,long_and_short: 11258 trades, 0.8 bp a trade, t 1.66.
- Why: profit not clear of luck (t 1.66); profit factor 1.06.

## liquidity_sweep on XAUUSD
Liquidity sweep: price pokes past yesterday's (or the overnight) high/low and closes back inside; trade back.
- Status: **KILLED at gate 1** (development years). Best setting level=prior_day,target=time: 1309 trades, -0.1 bp a trade, t -0.07.
- Why: loses money after costs; profit not clear of luck (t -0.07); profit factor 0.99; made money in only 22% of years; loses money with 50% wider spread.

## liquidity_sweep on US100
Liquidity sweep: price pokes past yesterday's (or the overnight) high/low and closes back inside; trade back.
- Status: **KILLED at gate 1** (development years). Best setting level=session_range,target=time: 2157 trades, -1.2 bp a trade, t -1.10.
- Why: loses money after costs; profit not clear of luck (t -1.10); profit factor 0.92; made money in only 20% of years; loses money with 50% wider spread.

## rsi2_pullback on US100
RSI(2) pullback: in an uptrend buy a sharp 1-2 day dip, sell when price is back above its 5-day average.
- Status: **KILLED at gate 1** (development years). Best setting rsi2<10: 82 trades, 47.4 bp a trade, t 2.14.
- Why: only 82 trades.

## exhaustion on US100
Exhaustion: after 3 or 4 lower closes in a row, buy; sell on the first up close.
- Status: **KILLED at gate 2 (held-back years)**. Setting carried forward: 3_in_a_row.
- Development: 141 trades, 42.0 bp a trade, t 2.10.
- Held-back 2015-2020: 59 trades, 3.4 bp a trade, t 0.15, luck check after correction p 0.880, random-trade check p 0.544.
- Why it died: not clear of luck after correction (p 0.880); random trades did as well (p 0.544).

## rsi2_pullback on XAUUSD
RSI(2) pullback: in an uptrend buy a sharp 1-2 day dip, sell when price is back above its 5-day average.
- Status: **KILLED at gate 1** (development years). Best setting rsi2<10,both_sides: 85 trades, 24.2 bp a trade, t 1.22.
- Why: only 85 trades; profit not clear of luck (t 1.22).

## exhaustion on XAUUSD
Exhaustion: after 3 or 4 lower closes in a row, buy; sell on the first up close.
- Status: **KILLED at gate 1** (development years). Best setting 4_in_a_row,both_sides: 125 trades, 25.4 bp a trade, t 1.78.
- Why: profit not clear of luck (t 1.78).

## rsi2_pullback on USDJPY
RSI(2) pullback: in an uptrend buy a sharp 1-2 day dip, sell when price is back above its 5-day average.
- Status: **KILLED at gate 1** (development years). Best setting rsi2<10,both_sides: 103 trades, 9.0 bp a trade, t 0.73.
- Why: profit not clear of luck (t 0.73); made money in only 40% of years.

## exhaustion on USDJPY
Exhaustion: after 3 or 4 lower closes in a row, buy; sell on the first up close.
- Status: **KILLED at gate 1** (development years). Best setting 4_in_a_row,both_sides: 145 trades, 11.0 bp a trade, t 1.60.
- Why: profit not clear of luck (t 1.60); made money in only 50% of years.

## Not run
- Kalman pairs: needs two markets that move together. Gold, US Tech 100 and USDJPY are not such a pair, so it was not run.
- Cubic (batch3a): the photo shows only the name, and there is no public strategy of that name to copy, so it was not run.
- Cross fair value (arch3): same, only the name is known.

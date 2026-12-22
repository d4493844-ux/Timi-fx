# TIMI analysis template

Copy the block, fill it in, send it to the checker. Leave a line blank if you did not use it.
Every line that has a fixed choice can be tested against history. Free-text lines are saved but not tested.

## Blank

```
PAIR:
TIMEFRAME:          (15M, 1H, 4H or 1D)
SIDE:               (BUY or SELL)
ENTRY:              (a price, or MARKET)
STOP:
TARGET:
VALID_FOR:          (hours the idea is allowed to play out before it is closed)

TREND:              (above EMA(n), below EMA(n), or NONE)
MOMENTUM:           (RSI(n) above x, RSI(n) below x, or NONE)
STRUCTURE:          (breakout of n-bar high, breakout of n-bar low, pullback to EMA(n), range edge, or NONE)
VOLATILITY:         (ATR(14) expanding, ATR(14) contracting, or NONE)

EVENT:              (news or session event and its time, free text)
OTHER:              (anything else you looked at, free text)
CONFIDENCE:         (1 to 5, your own feeling)
INVALIDATED_IF:     (what would make you drop the idea, free text)
```

## Filled example

```
PAIR: EURUSD
TIMEFRAME: 4H
SIDE: BUY
ENTRY: 1.0850
STOP: 1.0820
TARGET: 1.0910
VALID_FOR: 48

TREND: above EMA(50)
MOMENTUM: RSI(14) above 50
STRUCTURE: pullback to EMA(20)
VOLATILITY: NONE

EVENT: US CPI on Thursday 13:30
OTHER: London session low held twice
CONFIDENCE: 3
INVALIDATED_IF: 4H close below 1.0815
```

## What the checker will do with it

1. Read the pair on its own first, without looking at your side, and say whether it leans up, down or neither.
2. Find every past moment on that pair and timeframe where your TREND, MOMENTUM, STRUCTURE and VOLATILITY lines were all true.
3. Trade each one with your stop, target and VALID_FOR, after costs, one trade at a time.
4. Compare that with random entries that use the same stop, target and time limit.
5. Reply with win rate, break-even win rate, reward to risk, expectancy, number of past cases, and one verdict:
   SUPPORTED, PROMISING, NO BETTER THAN CHANCE, NOT PROFITABLE, or TOO FEW CASES.

Notes:

- A tighter set of conditions means fewer past cases. If there are fewer than 30, you get TOO FEW CASES, not a verdict.
- Your stop and target distances are the real test. A good read with a 5 pip stop in a market that moves 20 pips an hour will fail, and the checker will say so.
- The checker tests your rules, not your judgement. EVENT and OTHER lines are shown back to you but cannot be tested.

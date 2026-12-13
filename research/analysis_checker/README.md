# TIMI analysis checker

You send a filled template (`TEMPLATE.md`). It tells you how that setup did in past candles, against random starts, and what it thinks of the pair itself.

## What it does

1. Reads the template. Anything it has to guess is listed back to you as an assumption. Impossible setups (a buy with the stop above the entry, a missing timeframe) are rejected with the reason.
2. Downloads candle history for the pair and timeframe from Deriv, cached on disk.
3. Finds every past bar close where all your conditions were true. Enters at the next open, applies your stop, target and time limit, charges the spread, takes one trade at a time.
4. Starts the same trade rules at random bars as the coin-flip comparison, and reports the chance random starts do as well.
5. Gives a verdict from the same rules as the null engine: SUPPORTED, PROMISING, NO BETTER THAN CHANCE, NOT PROFITABLE or TOO FEW CASES.
6. Adds its own read of the latest bars, made without looking at your side.

Stop and target distances are copied from your entry price, and applied to every past case as fixed distances in pips.
If both are inside one candle, the stop is assumed to hit first. Gaps through the stop are not modelled.

Conditions it can test: price above or below EMA(n), RSI(n) above or below a level, breakout of an n-bar high or low, pullback to EMA(n), ATR(n) expanding or contracting.

## From the command line

    pip3 install --user numpy websockets
    python3 research/analysis_checker/check.py research/analysis_checker/examples/eurusd_corrected.txt
    python3 research/analysis_checker/check.py FILE --data ml/data/frxEURUSD.csv     # local 1 minute file instead of Deriv

## As a Telegram bot

1. In Telegram, message @BotFather, send /newbot, copy the token. A new bot is cleaner than the signals bot.
2. On the VPS or Cloud Shell:

        export TIMI_BOT_TOKEN="paste token"
        export TIMI_ALLOWED_CHAT_IDS=""
        nohup python3 research/analysis_checker/bot.py > bot.log 2>&1 &

3. Message your bot /id. It replies with your chat id. Stop the bot, set `TIMI_ALLOWED_CHAT_IDS` to that number, start it again.
4. Send /template, fill it in, send it back.

Only allowed chat ids get checks. The token and ids stay in environment variables, never in the repo.
The bot uses no Supabase.

## Limits

- A 3 to 6 month history of 15M candles is usually a few thousand bars. Tight setups give TOO FEW CASES. That means missing evidence, not a bad setup.
- Fills are at the next candle open with no slippage.
- It tests your rules, not your judgement. EVENT and OTHER are shown back but not tested.
- Deriv's candles are not identical to your broker's.

## Tests

    python3 research/analysis_checker/test_checker.py

## Signal bridge (bot signals into the checker)

The bot's signals have no indicator conditions, only symbol, action, stop and target percent, and hold minutes.
`signal_bridge.py` tests exactly that.

1. Export past signals: in the Supabase SQL editor run
   `select created_at, symbol, action, confidence, sl_pct, tp_pct, optimal_hold_mins from mt5_signals order by created_at;`
   and download the CSV.
2. `python3 research/analysis_checker/signal_bridge.py replay signals.csv` replays every signal on 1 minute Deriv
   candles and saves the record per symbol and side (data/replay_status.json).
3. A new signal is checked with `signal_bridge.py text "<the Telegram message>"`, or just forward it to the checker
   bot. Add the bot as admin of the signals channel and it checks every signal by itself and sends the verdict to
   your allowed chat.

CLEARED needs 100 or more replayed signals, a positive average after spread, beating random entries with the same
stop, target and hold (p at most 0.05 after Benjamini-Hochberg across all groups), and profit in 2 of 3 time thirds.
Everything else is NOT CLEARED.


## Honesty tools added in v6

- **Benjamini-Yekutieli (BHY) correction** replaces Benjamini-Hochberg in the signal replay, tick scalp and synthetic scan. BHY stays valid when the variants are correlated (nearby holds, delays and symbols are), at the price of being stricter. `benjamini_hochberg` is still in `signal_bridge.py` for comparison.
- **Lifetime trial ledger** (`trials.py`). Every run adds its variant count to `~/.timi_trials.json` and every report prints the running total and how many passes luck alone would give at p <= 0.05. `python3 research/analysis_checker/trials.py show` lists it, `trials.py add "label" COUNT` records tests done before the ledger existed. `TIMI_TRIAL_LOG=off` disables it.
- **Trade-order shuffle** (`risk_sim.py`). Reshuffles a set of trade returns thousands of times at your leverage and reports typical and bad-luck drawdown, the chance of losing half the account, and the Kelly leverage (zero when the average trade is not positive). The signal replay now prints this block for its biggest groups at 10x. For your own trades: `python3 research/analysis_checker/risk_sim.py trades_bps.txt --leverage 1,5,10,20,50 --block 5`, one trade per line, net return in basis points of the traded value.

## Walk-forward rule test (v7)

`walk_forward.py` tests 38 simple rules (momentum, breakout, moving-average crossover, mean reversion, always long or short, and the opposite of the trend rules) the way a trader would use them: at each step the best rule is chosen on past bars only, traded on the next stretch it has never seen, and only those unseen bars are scored. The same procedure then runs on 1000 shuffled-return price paths to measure what luck alone earns from "pick the best rule, then trade it". R_50 and R_100 are included as controls, because Deriv builds them as random walks: an edge found there means the test is broken.

    python3 research/analysis_checker/walk_forward.py                    # hourly bars, 8 forex and metal symbols plus 2 controls
    python3 research/analysis_checker/walk_forward.py --symbols frxEURUSD --gran 86400 --pages 3

Checked on 60 random walks: p <= 0.05 in 5% of them, as it should. Checked on planted momentum and reversal: both found, with the right rule family picked. It can only detect an edge of roughly 0.2 bps per bar or more on 8000 bars, and a weaker edge would not pay the spread anyway.

## Risk governor (v8)

`risk_governor.py` does not try to create an edge. It shapes the loss. Four levers, strongest first:

1. **Size to the gap.** A spike fills past a stop, so stop distance is not your loss. The tool computes the largest position value per unit of equity such that one spike of twice the worst gap ever measured costs at most your chosen share of the account.
2. **Fractional sizing.** Risk a share of current equity, so every loss shrinks the next position. Ruin becomes slow decay, and the bleed rate is proportional to size: halve the size, roughly double the half-life.
3. **Siphon.** Move a share of each new equity high into an account that never trades. The only lever that keeps money rather than rearranging risk.
4. **Session cap.** Stop after a set session loss and cap trades per session. Protects against a sizing mistake and cuts spread paid.

    python3 research/analysis_checker/risk_governor.py BOOM500:SELL --equity 500      # reads the saved replay
    python3 research/analysis_checker/risk_governor.py b500.txt --symbol JD75 --risk 0.005
    python3 research/analysis_checker/risk_governor.py BOOM500:SELL --measure BOOM500 # measure the gap from live ticks

The report always states the half-life of the account in trades and sessions, so the cost of continuing is visible. A test asserts that no combination of settings makes a negative-average strategy end above its start.

## Tail bound and drift watch (v9)

`tail_bound.py` replaces the invented "twice the worst gap" safety factor with a measured bound, by three methods that fail in different directions:

- **Conformal prediction** (split conformal): guaranteed coverage, distribution-free, but can never exceed the worst move already seen, and coverage above `1 - 1/(n+1)` is unreachable.
- **EVT** (peaks over threshold, generalized Pareto fitted by Grimshaw's profile MLE in pure numpy, validated against `scipy.stats.genpareto.fit` to three decimals): the only method that extrapolates past what has been seen. Reported with a bootstrap confidence interval; size from the upper end. The fitted shape says whether the tail is bounded at all.
- **Quantile regression** on the pinball loss, plus Mondrian (bucketed) conformal: makes the bound conditional on trailing volatility.

The recommended bound is the largest of the three.

Two things in here matter more than the methods. The **threshold is counted from the top**, not taken as a fixed percentile: on Boom and Crash a short position sees zero adverse move on ~99% of ticks, so a 95th-percentile threshold lands on zero, the exceedances become a mixture of noise and spikes, and the fit is meaningless. And the **threshold stability scan** pushes the threshold higher (never lower) and refuses to trust a fit whose answer swings by more than 1.5x.

    python3 research/analysis_checker/tail_bound.py BOOM500 --side short
    python3 research/analysis_checker/risk_governor.py BOOM500:SELL --equity 20 --tail-bound

`drift_watch.py` tests whether Deriv has retuned a synthetic index since a baseline window: spike rate (conditional binomial, the exact test for Poisson rates), ordinary volatility and spike size (permutation tests, so no distributional assumption and no scipy). One spike threshold is used across both windows, because recomputing it per window lets a volatility change hide a rate change. The report prints how many spikes are needed for the rate test to have power, and says UNDERPOWERED rather than "stable" when there are too few.

    python3 research/analysis_checker/drift_watch.py BOOM500 --pages 80

### Conditional tail

The number sizing needs is the adverse move **given a spike arrives**, not an unconditional quantile. On Boom 500 a short sees no adverse move on about 99.8% of ticks, so even a 99.9% unconditional quantile sits in the small end of the spike distribution and understates the exposure. `conditional_bound` applies conformal and EVT to the adverse moves alone, and the report leads with it.

Three guards keep a bad number out of the recommendation: a stability scan clamped to a single fit reports `stable = None` (untested, not stable); a quantile regression with fewer than 300 points or a negative volatility slope is excluded and the reason printed; and bounds computed at a coverage level that sits inside the point mass of quiet ticks are dropped from the candidate list. Every candidate is listed with its value, so the recommendation can be checked rather than taken.

### Two caps, not one

Sizing to the spike gap answers only "can I survive one spike". It says nothing about the steady loss from a negative average trade, and on a bleeding strategy the bleed binds long before the tail does. Measuring the real Boom 500 gap at 25 bps instead of the guessed 120 bps raised the spike cap from 0.83x to 4.07x, and at 4.07x the account halves in 43 sessions from drift alone with a 100% chance of losing half.

`bleed_exposure` solves for the largest exposure whose fractional-sizing half-life still meets a target (`--min-half-life`, in sessions, default 250), and the governor now enforces `min(spike cap, bleed cap)` and prints both with which one binds. A better tail measurement makes the spike cap looser, so without the second cap it would have made the advice worse.

Neither module is a signal. They measure risk and detect changes in the generator.


## Event-based execution (v10)

`execution.py` replaces the vectorized backtest with one execution path shared by the backtest and live trading. A strategy never touches prices or arithmetic: it sees a `Broker` and places orders, and the same strategy object runs against `BacktestBroker` or a live broker, so anything the backtest refuses live refuses too.

What it models that a vectorized backtest cannot:

- **No look-ahead.** An order placed while tick `t` is handled fills at tick `t+1`. A test feeds a 50% price drop right after the decision and asserts the strategy pays it.
- **Spread per fill.** Buys at the ask, sells at the bid, charged both ways. A round trip at a flat price costs exactly the spread, asserted to 9 decimals.
- **Stops gap through.** A stop fills at the first price *past* it, not at it. The test places a 20 bps stop, sends a 150 bps spike, and asserts the realised loss is 150 bps. This is the single behaviour that matters most on Boom and Crash, and it is the one a vectorized backtest always gets wrong in the strategy's favour.
- **Lot minimum and step.** A size under the minimum is rejected, not rounded up, because a rejected order is not a smaller order.
- **The size cap is enforced, not advised.** `RiskLimits(max_exposure=...)` takes the governor's cap and the broker refuses anything larger with a reason. A test runs the real case ($20 equity, Boom 500 at 6,048, 0.2 minimum lot, 0.87x cap) and asserts the order is refused and equity is untouched.
- **Margin and stop-out**, and the session loss cap.

`Result.net_bps` is one net return per closed trade, which is exactly what `risk_sim.py` and `risk_governor.py` take, so a strategy tested here is sized by the same tools with no reformatting.

    python3 research/analysis_checker/execution.py BOOM500 --side sell --equity 20 --min-lot 0.2 --max-exposure 0.87
    python3 research/analysis_checker/execution.py BOOM500 --side sell --equity 2000 --stop-bps 20 --hold 5

`compare_to_vectorized` reports what the naive backtest would have claimed on the identical trades, which isolates the cost of the gap-through assumption from everything else.

## Fit scan (v11)

`fit_scan.py` answers two questions together, because they interact: which symbols the account can legally trade at the governor's size cap, and what the execution engine does on them.

Tradability is `min_lot x contract_size x price <= equity x cap`. It has nothing to do with the strategy, and for a small account it rules out most symbols. The minimum lots in `MIN_LOT` are Deriv's published figures, they differ between its regional sites, and they must be verified in MT5 (right-click the symbol, Specification, "Volume min"); `--lots-file` takes a `symbol,min_lot` file to override them.

The backtest half is a self-check on the whole toolchain. The volatility indices are generated as a driftless random walk, so a fixed-direction trade on one has an expected return of exactly zero before costs and minus the spread after. The report prints that theoretical figure next to the measured one and flags any symbol that beats it by more than three standard errors as a suspected bug rather than an edge. On simulated walks all ten volatility indices come back within 2.5 standard errors of minus the spread, at every spread level, both sides, every hold length and every volatility level — which is the evidence that the engine is measuring and not flattering.

    python3 research/analysis_checker/fit_scan.py --equity 20 --cap 0.87
    python3 research/analysis_checker/fit_scan.py --equity 20 --cap 0.87 --backtest --pages 20

## Swap audit — experiment 1 (v12)

`swap_audit.py` decides whether a carry premium exists to harvest on Deriv **before** any strategy is built, from the two published swap numbers alone. No MT5, no prices, no conversion rates.

Model the broker as quoting a markup `m` either side of the true differential `X`, both in points: `swap_long = +X - m` and `swap_short = -X - m`. Two equations, two unknowns:

    X = (swap_long - swap_short) / 2
    m = -(swap_long + swap_short) / 2
    keep = swap_long / X

When `m` exceeds `X`, both sides pay and carry is structurally impossible on that pair however the portfolio is built. When `X` comfortably exceeds `m`, a premium survives.

On the six AUD pairs read off Deriv's own specification table, the markup is strikingly consistent at 2.85 to 4.15 points per side, while the differential varies with the rate gap. So the rule is: **carry survives where the interest differential exceeds roughly 3 points and dies where the two currencies have similar policy rates.** AUDUSD is the one that dies (differential 1.54 points against a 2.76 point markup) and AUD/USD policy rates are within 0.15% of each other. AUDJPY keeps 70%.

    python3 research/analysis_checker/swap_audit.py                      # the verified seed table
    python3 research/analysis_checker/swap_audit.py --fetch              # scrape all 70 instruments
    python3 research/analysis_checker/swap_audit.py --table pairs.csv    # instrument,swap_long,swap_short

The symmetric-markup model is an assumption. The report cross-checks it by comparing the implied differential against the real policy-rate gap, and `annualise` is validated against Deriv's own worked example from their swap calculator (0.2 lots short AUDJPY, about USD 1.76 a night).

### Getting the table out of the page

`spec_scrape.py` renders `deriv.com/trading-specifications` in headless Chromium and clicks through the tabs and pagination, because the rows are built by JavaScript and a plain HTTP request returns none of them. It writes `data/deriv_specs.csv`, which `swap_audit.py --table` reads directly.

It always saves the rendered HTML beside the CSV. The parsing is separated from the browser work and tested against saved markup — including a page with the columns in a different order, since Deriv's regional sites vary — so if the selectors miss on the live page the saved HTML can be parsed offline rather than guessed at. A table with no swap columns raises with the header it actually found.

    python3 research/analysis_checker/spec_scrape.py
    python3 research/analysis_checker/spec_scrape.py --html data/deriv_specs.html

## Structure audit and contract payoff (v13)

Two modules for the questions that remained after directional prediction was closed.

### `structure_audit.py`

For the families that are not symmetric random walks: Drift Switching, Trek, Skew Step, DEX, Daily Reset, Range Break. A cryptographically secure generator makes the next tick unpredictable; it does not make the process driftless. Those are separate claims and only the second closes a family. Three tests decide it:

1. **Drift.** Mean return over non-overlapping holds, with a confidence interval, against the spread. Zero drift means a fair game, so every entry rule has zero expectancy and the family closes whatever its internal structure.
2. **Regimes.** Overall drift can be zero while each regime has a drift of its own — a test plants exactly that case and asserts the drift test misses it while the regime test catches it. States come from trailing data only, and a test rewrites the price series mid-way to prove no state label sees its own future. A permutation null on the state labels gives the p-value.
3. **Step shape.** Up and down probabilities and sizes, and whether the probability-weighted asymmetry nets to zero. Skew Step's 80/20 claim is a shape if it nets to zero and a drift if it does not; tests cover both cases.

The report always states the smallest drift the sample could detect, so "no drift" never gets confused with "not measured".

### `payoff.py`

The one question with no forecasting in it. Deriv publishes each index's volatility, which fixes the true probability of every contract outcome by arithmetic, so `fair payout = 1/p` and `house edge = 1 - p x payout`.

One result falls out before any quote is fetched. These are built as price martingales — confirmed by the 85,547-trade measurement — and a flat mean with a log-normal shape means a falling median:

    P(price ends higher) = Phi(-sigma sqrt(T) / 2) < 0.5

So Rise is structurally the worse side, by an amount that grows with volatility and duration: 0.02% on R_100 over ten seconds, 2.09% over a day, 5.22% on Volatility 250 (1s) over a day. If a broker quotes one payout for both sides of a long-dated high-volatility contract, the Fall side carries a materially smaller edge. A test asserts that case turns the house edge negative.

    python3 research/analysis_checker/payoff.py table
    python3 research/analysis_checker/payoff.py quote --symbol R_100 --duration 300
    python3 research/analysis_checker/structure_audit.py --list

### Finding the real symbol codes

`symbols.py` calls Deriv's `active_symbols` and groups the result, because every code I guessed was wrong and a wrong code fails validation without measuring anything. It marks each symbol `[closed]` if its drift is already measured at zero, or `[untested]` if it belongs to a family Deriv describes as having drift, bias, asymmetric steps, resets or boundary events, and prints a ready-made `structure_audit.py` command for the untested ones. Tests cover both gateway response shapes, since the newer one returns `underlying_symbol` and plain market keys while the legacy one returns `symbol` and `*_display_name`.

`payoff.py quote` now tries `underlying_symbol` and then `symbol`, rather than assuming which gateway answered, and on failure says to get the real code from `symbols.py`.

    python3 research/analysis_checker/symbols.py --structured
    python3 research/analysis_checker/symbols.py --grep "drift|trek|skew|dex"

## Predictability measurement (v14)

`predictability.py` answers "what IS predictable here" with measurements rather than assumptions, then answers the different question that decides whether it matters: does knowing it convert into expectancy?

Six properties: direction (in-sample R-squared from recent returns, deliberately an upper bound), volatility level against the published figure, volatility memory (whether the level itself persists), range calibration (how often the move stays inside the band the specification predicts), event rate and event direction against the published spec.

The answer that falls out is a single distinction. Everything predictable about these instruments describes the **distribution** of future prices, and the distribution is centred on today's price because they are martingales. A distribution known perfectly still has a mean of zero, so trading the index cannot harvest it. It becomes money only against something whose **price** depends on that distribution, where the edge is the gap between the true probability and what you are charged. That is `payoff.py`, and it needs no forecast.

Volatility memory is the discriminator between families: zero for a constant-volatility index, strongly positive for a switching one. A test plants exactly that case and asserts direction stays unpredictable while the volatility level does not.

### The p-value floor

A permutation test with `sims` draws cannot return a p-value below `1/(sims+1)`, so a hardcoded 0.01 threshold is unreachable below about 100 simulations. This was a live bug: an R-squared of 0.39 against a chance level of 0.00005 was reported as "no clustering" purely because the run used 60 simulations. `significant()` now clears `max(alpha, 1.5/(sims+1))`, the floor is printed next to every p-value, and a test asserts an overwhelming effect is found at 60, 200 and 500 simulations alike.

    python3 research/analysis_checker/predictability.py --symbols R_100,BOOM500,1HZ100V --pages 40

## Contract scanner (v15)

`contract_scan.py` prices Deriv's contract menu two ways and reports where the two disagree.

The index itself cannot be traded profitably — the mean is zero, and that is arithmetic. But a contract's fair value depends on the whole distribution, not just its mean, and the distribution is published. So every contract has a computable fair price.

The reason to expect a gap: **Boom and Crash are jump processes. The volatility indices are diffusions.** Barrier mathematics for the two is not approximately the same:

- diffusion: `P(touch b)` from the reflection principle on Brownian motion
- jump: `P(touch b)` is essentially `P(at least one spike arrives) = 1 - (1-rate)^N`

`fit_jump` measures the spike rate, spike size and inter-spike drift from tick history (the drift is what makes the mean zero and it is published nowhere). `matched_vol` then derives the constant volatility a generic estimator would infer from the same data, so **both models carry identical total variance and differ only in the shape of the process** — a test asserts exactly that, and another asserts the two models agree to within 3 points on an actual diffusion.

On a simulated Boom 500 the gaps reach 50 percentage points of probability. The largest is Rise/Fall: over 60 ticks the jump model says the price ends higher 10.6% of the time, the diffusion model says 50.3%. Over a window that short you expect 0.12 spikes, so the price usually just drifts down. Correct payouts would be 1.119x for Fall and 9.434x for Rise, not anything near even money.

    python3 research/analysis_checker/contract_scan.py models --symbol BOOM500 --pages 40
    python3 research/analysis_checker/contract_scan.py list --symbol BOOM500

Both columns are simulated, so they carry sampling error; the report says to treat a gap under 0.01 as noise. `list` fetches the live `contracts_for` menu, which is the search space: a market maker quoting dozens of contract types across fifty indices continuously is pricing a great many things, and they do not all have to be right.

### Exact pricing on a fixed-step walk

`predictability.py` now separates two things a near-perfect volatility-memory R-squared can mean: volatility that **clusters**, or an absolute move that is **deterministic**. The second is much stronger and needs a different pricing model. On stpRNG the measurement is R-squared 0.995, and `step_size` identifies why: every tick moves by exactly 0.1, which at a price of 7,307 is 0.1368 bps — matching the measured per-tick volatility exactly.

So Step Index is not a diffusion. It is a **simple symmetric random walk with a known step**, and that makes barrier probabilities exact combinatorics:

    P(max >= k within n steps) = 2 P(S_n >= k) - P(S_n = k)

`rw_reaches` computes this in exact integer arithmetic (verified against brute-force enumeration of every path for n up to 12, all k) and falls back to the Brownian limit above 2,000 steps, with the handover checked for agreement. Integers throughout, divided once at the end, so no overflow at 50,000 steps.

The case that needs no arithmetic is the valuable one: **after N ticks the price cannot have moved more than N x 0.1368 bps.** A 10 bps barrier is 74 steps away, so over 60 ticks the touch probability is exactly zero — not small, zero. A touch contract there can never pay; a no-touch contract there is a certainty with a fair payout of exactly 1.0000, and any payout above that is riskless. No diffusion model ever returns an exact zero, which is precisely why using the wrong model on this instrument is expensive.

    python3 research/analysis_checker/contract_scan.py step --symbol stpRNG --pages 40

### Diagnostics on the live menu

`list_contracts` originally caught every API failure and raised one generic "check the code" message, which hid the actual reason. It now tries four request shapes across three gateways — Deriv runs more than one and they accept different field names — and on failure reports what each attempt actually said. A reply that arrives but carries no contract list is reported as a response-shape change rather than a bad symbol, with the reply's keys, since those are completely different problems with different fixes. Tests assert the real error survives, that more than one gateway is attempted, and that the first working request shape is the one used.

    python3 research/analysis_checker/contract_scan.py list --symbol stpRNG

## clock_study.py - the fix-window event study (edge 1)

Tests the Krohn, Mueller and Whelan (JF 2024) finding that the dollar rises before the Tokyo, ECB and
London fixes and falls after, on Deriv's own prices and spread.

    python3 research/analysis_checker/clock_study.py --symbols frxUSDJPY --fix tokyo
    python3 research/analysis_checker/clock_study.py --symbols frxEURUSD,frxGBPUSD --fix london

A fix is a clock time, so no external calendar is needed. Tokyo is always 00:55 UTC because Japan has no
daylight saving; London and ECB shift with their own summer time, handled by zoneinfo rather than by hand.

Three guards, because the effect is about one spread wide:
  - net of a round trip on each leg, with --spread-bps from Deriv's own specification
  - against random windows of the same length at other times of day, not against zero
  - year by year, because the paper reports the effect weakening after 2014

Detection floor is printed, so a null result says whether the sample could have found the effect at all.

## Long-feed rerun: gotobi and gold hours on history back to 2000

`long_feed.py` reruns the two tests that Deriv's 366 days of intraday history could not resolve. The gotobi split's floor was 6.80 bps and the gold hour contrast's was 1.97 bps/hour, both above the published effects. On 1-minute history from 2000 the expected floors are about 1.4 bps and 0.45 bps/hour. It measures the gross effect on the long feed, checks once that the feed moves with Deriv's prices, and charges Deriv's spread on top. It reads files and candles only.

The feed is HistData.com's free 1-minute ASCII bars, downloaded in a browser, one ZIP per year (one per month for the current year), dropped unopened into `research/analysis_checker/data/histdata/`. USDJPY runs from 2000, XAUUSD from about 2009. HistData stamps bars in EST with no daylight saving, so the loader adds 5 hours all year. A Dukascopy CSV exported from its website in GMT, or an `epoch,open,high,low,close` file, loads too. The merged feed is cached as `data/long_feed_<SYMBOL>.npz`. Dukascopy is not fetched automatically, because its data API now sits behind a bot check.

What runs, fixed before the long feed was seen:

- **Transfer check:** Deriv `frxUSDJPY` and `frxXAUUSD` 15-minute returns against the feed over the overlap, at clock lags from -60 to +60 minutes. It needs 0.95 at lag 0. A best match at another lag means the feed's clock is wrong. The fix-window return is also measured on both feeds on the same days.
- **Gotobi split:** the paper's window, 415 minutes before the 09:55 JST fix and 125 after. Gotobi days are compared with other days, and all days with random windows at other times of day (the Ito and Yamada all-days claim). It is split by era (default 2000-2009, 2010-2019, 2020 on) and by year. Japanese bank holidays come from rules covering 2000 onward, checked against clock_study's 2025-2027 list. They are dropped because there is no fix on them. Mondays mostly drop out because 03:00 JST Monday is before the market reopens.
- **Gold hour profile:** pooled observations per hour, as the corrected session_study does. An eastern hour (01:00-08:00 UTC) is compared with any other hour, by era. The long-the-east-block trade is shown net of the spread.

Windows are measured at bar close (open stamp plus bar length), so the 09:55 price really is 09:55's. Every line prints its detection floor and says CANNOT RESOLVE when the floor sits above the published effect. `--spread SYMBOL=bps` is Deriv's quoted spread, the cost of one round trip. Without it the spread comes from `parser.COST_PIPS`. The reversal is charged two round trips, and every cost line is shown again at +50% spread. Trials go to the ledger: two plus one per era for gotobi, one plus one per era for gold.

    python3 research/analysis_checker/long_feed.py --inventory
    python3 research/analysis_checker/long_feed.py
    python3 research/analysis_checker/long_feed.py --only gotobi --spread USDJPY=0.9
    python3 research/analysis_checker/long_feed.py --no-deriv --eras 2000-2009,2010-2026
    python3 research/analysis_checker/test_long_feed.py

Offline tests cover the holiday rules against the existing list and known older dates, gotobi roll-back, the HistData and Dukascopy formats (EST with no summer shift, local-time exports refused), ZIP loading with status files and other pairs ignored, de-duplication, a planted gotobi flow found and a flat feed reported as a null with its floor, the floor halving with four times the data, a planted gold hat shape found and priced, a matching Deriv series passing the transfer check, a one-hour clock offset caught, an unrelated series failing, and an end-to-end run without Deriv. Gotobi days are saved to `data/long_feed_gotobi_days.csv`.

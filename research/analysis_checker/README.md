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

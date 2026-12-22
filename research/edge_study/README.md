# TIMI edge study

The full edge retest, from data download to verdicts, using the null engine in `research/null_engine`.

## Run it on Cloud Shell

    cd ~/Timi-fx && git pull
    pip3 install --user numpy
    python3 research/edge_study/run_study.py selftest        # 10 seconds, no downloads, checks the setup
    python3 research/edge_study/run_study.py fetch           # downloads data, a few minutes
    nohup python3 research/edge_study/run_study.py run --jobs 2 > study.log 2>&1 &
    tail -f study.log

The result lands in `research/edge_study/results/<timestamp>/summary.md`.
To let Claude read it: `git add research/edge_study/results && git commit -m "Edge study results" && git push`.

## What it tests

- 10 crypto and gold-proxy symbols, daily and hourly. 11 FX pairs, daily.
- 5 rule families: momentum, EMA cross, Donchian breakout, RSI reversion, z-score reversion. 35 fixed parameter sets.
- Walk-forward: parameters are chosen on past data only and judged on the next unseen window.
- Costs per round trip: crypto 20 bps, gold proxy 10 bps, FX 2.5 bps.

## How the verdict is reached

1. Each (asset, family) test gets the null engine verdict and a random-entry p-value.
2. Benjamini-Hochberg at 10% is applied across every test, because running about 170 tests produces false SUPPORTED results by chance alone.
3. A survivor needs SUPPORTED from the engine and a BH pass.
4. The whole study is repeated on shuffled-return copies of the same series. Survivors there are false alarms by construction. If the real run is not clearly above the placebo run, the real SUPPORTED results are noise.

## Limits

- ECB FX data is one fixing per day, not tradable quotes. Treat FX results as indicative.
- Gold is proxied by PAXG.
- Hourly crypto covers the last 2 years only.
- Fills assumed at bar close. A survivor is a candidate for forward paper testing, not proof.

## Tests

    python3 research/edge_study/test_edge_study.py

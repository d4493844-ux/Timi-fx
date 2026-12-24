## SCT on real prices and the live paper test

Three files put the Stochastic Counterwalk Theory to work. The theory and its proofs are in the Stochastic Counterwalk Theory doc.

- `sct_index.py`: the deviation index. Directional reading R_dir (drift test plus the Lo-MacKinlay robust variance ratio) and shape reading R_shape (ARCH-LM plus order-3 permutation entropy), combined by Stouffer's method. numpy only.
- `sct_real.py`: steps 1 and 2. Downloads 1-minute, 1-hour and daily candles from Deriv (daily gold and FX since 2000 from Yahoo with `--yahoo`), measures how often each reading fires against the 1% luck gives and how long runs of leans last, then splits the history by time. A series is FLAGGED only if it leans more than luck allows on the older 70%, after a Bonferroni correction across all series. It HOLDS only if it still leans on the unseen 30% and the counterwalk bet still makes money after the spread. Report: `research/analysis_checker/data/sct_real_report.txt`.
- `sct_paper.py`: step 3. Each run moves two paper accounts forward on new closed 1-hour Deriv candles: the gated bet (one unit with the estimated lean while R_dir is above the alarm, after the spread) and the detector account (Proposition 3: crossing 100x is evidence at the 1% level that the market leans). Forward only, nothing backfilled.
- `.github/workflows/sct_paper.yml` (on main, because GitHub only runs scheduled workflows from the default branch): runs `sct_paper.py` from xs-research every hour at minute 17 and commits `ledger.csv`, `state.json` and `SUMMARY.md` to a separate branch, `sct-paper`, so your working branches are never touched.

Symbols: gold and four FX pairs, with five Deriv synthetics as the control that should stay quiet. Spreads are conservative defaults in basis points per round trip (gold 2, EURUSD 0.9, GBPUSD 1.0, USDJPY 0.9, AUDUSD 2.0, synthetics 4); change one with `--spread frxXAUUSD=3`.

    python3 research/analysis_checker/test_sct.py
    python3 research/analysis_checker/sct_real.py --yahoo
    python3 research/analysis_checker/sct_real.py --symbols frxXAUUSD,R_75 --tfs 1H --pages-1m 80
    python3 research/analysis_checker/sct_real.py --offline ml/data
    python3 research/analysis_checker/sct_paper.py --state-dir /tmp/sct_try

To see the paper test: open the `sct-paper` branch on GitHub and read `SUMMARY.md`. To run it once by hand: Actions tab, "SCT paper test", "Run workflow".

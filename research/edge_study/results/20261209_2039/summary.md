# TIMI edge study  (2026-12-09 20:39 UTC)

Plan hash 6e9b9d03dcc1. 155 tests (series x family). Walk-forward, 4 folds, first 40% of each series used only for the first tuning. Costs charged per round trip. BH false discovery rate 10% across all 155 tests.

## Survivors (SUPPORTED by the engine and pass BH)

None. No test survived both the engine and the multiple-testing correction.

## Verdict counts

- NOT PROFITABLE: 94
- NO BETTER THAN CHANCE: 19
- PROMISING, NOT CONFIRMED: 18
- TOO FEW TRADES: 17
- SUPPORTED: 7

## Closest to an edge (lowest p, any verdict)

| series | family | verdict | trades | expectancy bps | random bps | p | BH |
|---|---|---|---|---|---|---|---|
| EURGBP_1d | rsi_reversion | SUPPORTED | 99 | 46.9 | -3.4 | 0.0060 | no |
| AUDJPY_1d | rsi_reversion | SUPPORTED | 34 | 188.4 | -32.3 | 0.0117 | no |
| SOLUSDT_1h | rsi_reversion | SUPPORTED | 174 | 65.6 | -23.1 | 0.0132 | no |
| DOGEUSDT_1h | rsi_reversion | SUPPORTED | 127 | 51.5 | -58.6 | 0.0190 | no |
| EURGBP_1d | zscore_reversion | SUPPORTED | 179 | 22.2 | -3.4 | 0.0192 | no |
| LINKUSDT_1h | zscore_reversion | SUPPORTED | 358 | 9.4 | -25.1 | 0.0282 | no |
| BNBUSDT_1d | rsi_reversion | SUPPORTED | 40 | 490.2 | -22.6 | 0.0310 | no |
| NZDUSD_1d | zscore_reversion | PROMISING, NOT CONFIRMED | 128 | 33.8 | -7.1 | 0.0647 | no |
| BTCUSDT_1h | rsi_reversion | PROMISING, NOT CONFIRMED | 202 | 11.7 | -22.3 | 0.0705 | no |
| LTCUSDT_1d | zscore_reversion | PROMISING, NOT CONFIRMED | 115 | 91.9 | -59.3 | 0.0745 | no |
| USDJPY_1d | rsi_reversion | PROMISING, NOT CONFIRMED | 73 | 60.1 | -8.5 | 0.0902 | no |
| EURJPY_1d | rsi_reversion | PROMISING, NOT CONFIRMED | 237 | 15.1 | -6.8 | 0.0902 | no |
| DOGEUSDT_1h | zscore_reversion | PROMISING, NOT CONFIRMED | 212 | 4.7 | -31.2 | 0.0947 | no |
| LINKUSDT_1h | rsi_reversion | PROMISING, NOT CONFIRMED | 106 | 34.9 | -37.9 | 0.1110 | no |
| NZDUSD_1d | rsi_reversion | PROMISING, NOT CONFIRMED | 211 | 17.3 | -4.6 | 0.1147 | no |

## By family

| family | tests | positive expectancy | SUPPORTED | survivors |
|---|---|---|---|---|
| donchian | 31 | 8 | 0 | 0 |
| ema_cross | 31 | 5 | 0 | 0 |
| momentum | 31 | 8 | 0 | 0 |
| rsi_reversion | 31 | 18 | 5 | 0 |
| zscore_reversion | 31 | 11 | 2 | 0 |

## By asset class

| class | tests | positive expectancy | SUPPORTED | survivors |
|---|---|---|---|---|
| crypto_1d | 45 | 17 | 1 | 0 |
| crypto_1h | 45 | 9 | 3 | 0 |
| fx_1d | 55 | 19 | 3 | 0 |
| gold_proxy_1d | 5 | 3 | 0 | 0 |
| gold_proxy_1h | 5 | 2 | 0 | 0 |

## Placebo control (same series, returns shuffled, no structure left)

- Real data: 7 SUPPORTED of 155, 0 survivors
- Placebo: 8 SUPPORTED of 155, 0 survivors
- SUPPORTED counts on placebo are pure false alarms. If real is not clearly above placebo, treat the real SUPPORTED results as noise.

## Data used

- ADAUSDT_1d: 3158 rows, 1523923200000 to 1796688000000, sha256 ad96f49d1012
- ADAUSDT_1h: 17519 rows, 1733778000000 to 1796842800000, sha256 adae8912b4ff
- AUDJPY_1d: 7154 rows, 1999-01-04 to 2026-12-09, sha256 1f461fbbcc6b
- AUDUSD_1d: 7154 rows, 1999-01-04 to 2026-12-09, sha256 9a4b925edd8c
- BNBUSDT_1d: 3320 rows, 1509926400000 to 1796688000000, sha256 5dc45bf8ac67
- BNBUSDT_1h: 17519 rows, 1733778000000 to 1796842800000, sha256 65f17a32ccc4
- BTCUSDT_1d: 3401 rows, 1502928000000 to 1796688000000, sha256 78ccc036990d
- BTCUSDT_1h: 17519 rows, 1733778000000 to 1796842800000, sha256 c49e2e87789f
- DOGEUSDT_1d: 2714 rows, 1562284800000 to 1796688000000, sha256 1e8356fee25d
- DOGEUSDT_1h: 17519 rows, 1733778000000 to 1796842800000, sha256 11556c475ef6
- ETHUSDT_1d: 3401 rows, 1502928000000 to 1796688000000, sha256 ee5861a51317
- ETHUSDT_1h: 17519 rows, 1733778000000 to 1796842800000, sha256 f96ddaad7d80
- EURGBP_1d: 7154 rows, 1999-01-04 to 2026-12-09, sha256 95a3cd3a7c92
- EURJPY_1d: 7154 rows, 1999-01-04 to 2026-12-09, sha256 f2d757a54af1
- EURUSD_1d: 7154 rows, 1999-01-04 to 2026-12-09, sha256 be514e027d5b
- GBPJPY_1d: 7154 rows, 1999-01-04 to 2026-12-09, sha256 6415c74ca741
- GBPUSD_1d: 7154 rows, 1999-01-04 to 2026-12-09, sha256 1127d7de42e3
- LINKUSDT_1d: 2884 rows, 1547596800000 to 1796688000000, sha256 388189e40c4f
- LINKUSDT_1h: 17519 rows, 1733778000000 to 1796842800000, sha256 f6c95d381b7e
- LTCUSDT_1d: 3283 rows, 1513123200000 to 1796688000000, sha256 469355886279
- LTCUSDT_1h: 17519 rows, 1733778000000 to 1796842800000, sha256 a996efd5b602
- NZDUSD_1d: 7154 rows, 1999-01-04 to 2026-12-09, sha256 9f235f0e811c
- PAXGUSDT_1d: 2294 rows, 1598572800000 to 1796688000000, sha256 f227c4ad5b4b
- PAXGUSDT_1h: 17519 rows, 1733778000000 to 1796842800000, sha256 5df2b3f95653
- SOLUSDT_1d: 2311 rows, 1597104000000 to 1796688000000, sha256 136839d0c9e7
- SOLUSDT_1h: 17519 rows, 1733778000000 to 1796842800000, sha256 a33075214879
- USDCAD_1d: 7154 rows, 1999-01-04 to 2026-12-09, sha256 6b9051cc1a04
- USDCHF_1d: 7154 rows, 1999-01-04 to 2026-12-09, sha256 3b877d939e28
- USDJPY_1d: 7154 rows, 1999-01-04 to 2026-12-09, sha256 7bf73969c285
- XRPUSDT_1d: 3141 rows, 1525392000000 to 1796688000000, sha256 7507aecb1f14
- XRPUSDT_1h: 17519 rows, 1733778000000 to 1796842800000, sha256 212cb0ffe906

## Limits

- Fills are assumed at the bar close. FX daily uses ECB fixings, which are not tradable quotes.
- Gold is proxied by PAXG, a gold-backed token.
- A survivor is a candidate for forward paper testing, not a proven edge.
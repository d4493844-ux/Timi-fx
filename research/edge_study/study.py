"""
TIMI edge study: the full retest, from data to verdicts.

Pre-registered plan (fixed before any result is seen):
  * Universe: UNIVERSE below. No asset is added or removed after seeing results.
  * Families: five causal rule families, each with a fixed parameter grid.
  * Method: for every (asset, family) the null engine's walk-forward mode. Only
    out-of-sample trades are scored. Costs are charged on every round trip.
  * Multiple testing: every (asset, family) test counts. Benjamini-Hochberg at
    q = 10% is applied across ALL tests, tests that could not be scored count as
    p = 1. A result is a SURVIVOR only if it is SUPPORTED by the engine AND
    passes BH.
  * Placebo: the whole study is repeated on the same series with returns
    shuffled (all structure destroyed). Any survivors there are false alarms by
    construction, and show what the study alone would hallucinate.
"""
import hashlib
import json
import os
import sys
import zlib
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from typing import Dict, List, Optional

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))  # research/

from null_engine import strategies  # noqa: E402
from null_engine.core import make_grid, run_tuned, MIN_TRADES  # noqa: E402
from edge_study import data_sources as ds  # noqa: E402

FDR_Q = 0.10
N_FOLDS = 4
FIRST_FRAC = 0.4
N_SIMS = 4000
N_BOOT = 300

CRYPTO = ["BTC", "ETH", "BNB", "XRP", "ADA", "DOGE", "LTC", "LINK", "SOL"]
FX = list(ds.ECB_PAIRS)


def build_universe() -> List[Dict]:
    u = []
    for c in CRYPTO + ["PAXG"]:
        sym = f"{c}USDT"
        klass = "gold_proxy" if c == "PAXG" else "crypto"
        cost = 10.0 if c == "PAXG" else 20.0
        u.append(dict(name=f"{sym}_1d", file=f"{sym}_1d.csv", source="binance", symbol=sym,
                      interval="1d", tf="1d", klass=klass, cost_bps=cost))
        u.append(dict(name=f"{sym}_1h", file=f"{sym}_1h.csv", source="binance", symbol=sym,
                      interval="1h", tf="1h", klass=klass, cost_bps=cost))
    for p in FX:
        u.append(dict(name=f"{p}_1d", file=f"{p}_1d.csv", source="ecb", symbol=p,
                      interval="1d", tf="1d", klass="fx", cost_bps=2.5))
    return u


def build_grids() -> Dict[str, List[Dict]]:
    return {
        "momentum": make_grid(lb=[5, 10, 20, 40, 60, 120, 200]),
        "ema_cross": [dict(fast=f, slow=s) for f, s in
                      [(5, 20), (8, 21), (10, 50), (20, 100), (50, 200)]],
        "donchian": make_grid(n=[10, 20, 40, 55, 100]),
        "rsi_reversion": [dict(n=n, lo=lo, hi=hi) for n in (7, 14, 21)
                          for lo, hi in ((30, 70), (20, 80), (25, 75))],
        "zscore_reversion": make_grid(n=[10, 20, 50], z=[1.0, 1.5, 2.0]),
    }


def plan_dict(universe, grids) -> Dict:
    plan = {"version": "edge_study_v1", "fdr_q": FDR_Q, "folds": N_FOLDS,
            "first_frac": FIRST_FRAC, "n_sims": N_SIMS, "min_trades": MIN_TRADES,
            "grids": grids, "universe": [{k: u[k] for k in ("name", "klass", "tf", "cost_bps")}
                                         for u in universe]}
    plan["hash"] = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()[:12]
    return plan


# ------------------------------------------------------------------ fetch
def fetch_all(data_dir: str, universe: List[Dict], refresh: bool = False) -> List[str]:
    failures = []
    ecb = None
    for u in universe:
        path = os.path.join(data_dir, u["file"])
        if os.path.exists(path) and not refresh:
            print(f"  have  {u['name']}")
            continue
        try:
            if u["source"] == "binance":
                if u["interval"] == "1d":
                    start = 1502928000000  # 2017-08-17, Binance start
                else:
                    start = int((datetime.now(timezone.utc).timestamp() - 730 * 86400) * 1000)
                rows = ds.fetch_binance(u["symbol"], u["interval"], start)
            else:
                ecb = ecb or ds.fetch_ecb()
                rows = ds.ecb_pair_series(ecb, u["symbol"])
            if len(rows) < 300:
                raise RuntimeError(f"only {len(rows)} rows")
            ds.save_series(path, rows)
            print(f"  got   {u['name']}  {len(rows)} rows")
        except Exception as e:  # keep going, report at the end
            failures.append(f"{u['name']}: {e}")
            print(f"  FAIL  {u['name']}: {e}")
    return failures


# --------------------------------------------------------------- statistics
def benjamini_hochberg(pvals: List[float], q: float) -> List[bool]:
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    cutoff = None
    for rank, i in enumerate(order, 1):
        if pvals[i] <= q * rank / m:
            cutoff = pvals[i]
    return [cutoff is not None and p <= cutoff for p in pvals]


def placebo_closes(closes: List[float], seed: int) -> List[float]:
    rng = np.random.default_rng(seed)
    r = np.diff(np.log(np.asarray(closes, float)))
    rng.shuffle(r)
    return list(closes[0] * np.exp(np.concatenate([[0.0], np.cumsum(r)])))


# ------------------------------------------------------------------- worker
def run_series(task: Dict) -> List[Dict]:
    u, data_dir, placebo = task["entry"], task["data_dir"], task["placebo"]
    families = task["families"]
    grids = build_grids()
    _, closes = ds.load_series(os.path.join(data_dir, u["file"]))
    seed0 = zlib.crc32(u["name"].encode())
    if placebo:
        closes = placebo_closes(closes, seed0)
    rows = []
    for fam in families:
        base = {"series": u["name"], "klass": u["klass"], "tf": u["tf"], "family": fam,
                "bars": len(closes), "cost_bps": u["cost_bps"]}
        if len(closes) < 500:
            rows.append({**base, "verdict": "TOO FEW TRADES", "p": 1.0, "note": "series too short"})
            continue
        try:
            r = run_tuned(closes, strategies.REGISTRY[fam], grids[fam], cost=u["cost_bps"] / 1e4,
                          n_folds=N_FOLDS, first_frac=FIRST_FRAC, n_sims=task["n_sims"],
                          n_boot=N_BOOT, seed=seed0 % 100000)
        except ValueError as e:
            rows.append({**base, "verdict": "ERROR", "p": 1.0, "note": str(e)})
            continue
        m = r["metrics"]
        re_ = r.get("random_entry")
        ref = r.get("in_sample_best")
        rows.append({**base, "verdict": r["verdict"], "n_trades": m["n"],
                     "win_rate": m.get("win_rate"), "expectancy_bps": 1e4 * m["expectancy"] if m["n"] else None,
                     "profit_factor": m.get("profit_factor"), "max_drawdown": m.get("max_drawdown"),
                     "p": re_["p_value"] if re_ else 1.0,
                     "random_mean_bps": 1e4 * re_["random_mean"] if re_ else None,
                     "in_sample_best_bps": 1e4 * ref[1] if ref else None,
                     "min_detectable_bps": 1e4 * r["min_detectable_edge"] if "min_detectable_edge" in r else None})
    return rows


def run_all_series(universe, data_dir, families, jobs, placebo, n_sims) -> List[Dict]:
    tasks = [dict(entry=u, data_dir=data_dir, placebo=placebo, families=families, n_sims=n_sims)
             for u in universe if os.path.exists(os.path.join(data_dir, u["file"]))]
    rows: List[Dict] = []
    if jobs > 1:
        with ProcessPoolExecutor(max_workers=jobs) as ex:
            for i, part in enumerate(ex.map(run_series, tasks), 1):
                rows += part
                print(f"  [{'placebo' if placebo else 'real'}] {i}/{len(tasks)} {tasks[i-1]['entry']['name']}", flush=True)
    else:
        for i, t in enumerate(tasks, 1):
            rows += run_series(t)
            print(f"  [{'placebo' if placebo else 'real'}] {i}/{len(tasks)} {t['entry']['name']}", flush=True)
    keep = benjamini_hochberg([r["p"] for r in rows], FDR_Q) if rows else []
    for r, k in zip(rows, keep):
        r["bh_pass"] = bool(k)
        r["survivor"] = bool(k and r["verdict"] == "SUPPORTED")
    return rows


# ------------------------------------------------------------------- report
def _fmt(x, d=1):
    return "n/a" if x is None else f"{x:.{d}f}"


def _table(rows: List[Dict], limit: Optional[int] = None) -> List[str]:
    L = ["| series | family | verdict | trades | expectancy bps | random bps | p | BH |",
         "|---|---|---|---|---|---|---|---|"]
    for r in rows[:limit]:
        L.append(f"| {r['series']} | {r['family']} | {r['verdict']} | {r.get('n_trades', 0)} | "
                 f"{_fmt(r.get('expectancy_bps'))} | {_fmt(r.get('random_mean_bps'))} | "
                 f"{r['p']:.4f} | {'yes' if r.get('bh_pass') else 'no'} |")
    return L


def _counts(rows):
    c: Dict[str, int] = {}
    for r in rows:
        c[r["verdict"]] = c.get(r["verdict"], 0) + 1
    return c


def write_report(real: List[Dict], placebo: Optional[List[Dict]], plan: Dict,
                 data_info: Dict, out_dir: str, failures: List[str]) -> str:
    os.makedirs(out_dir, exist_ok=True)
    m = len(real)
    L = [f"# TIMI edge study  ({datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC)", "",
         f"Plan hash {plan['hash']}. {m} tests (series x family). Walk-forward, "
         f"{N_FOLDS} folds, first {int(FIRST_FRAC * 100)}% of each series used only for the first tuning. "
         f"Costs charged per round trip. BH false discovery rate {int(FDR_Q * 100)}% across all {m} tests.", ""]
    if failures:
        L += ["Data that could not be downloaded (excluded): " + "; ".join(failures), ""]
    surv = sorted([r for r in real if r["survivor"]], key=lambda r: r["p"])
    L += ["## Survivors (SUPPORTED by the engine and pass BH)", ""]
    L += _table(surv) if surv else ["None. No test survived both the engine and the multiple-testing correction."]
    L += ["", "## Verdict counts", ""]
    for v, n in sorted(_counts(real).items(), key=lambda x: -x[1]):
        L.append(f"- {v}: {n}")
    bh_only = [r for r in real if r["bh_pass"] and not r["survivor"]]
    if bh_only:
        L += ["", "## Passed BH but not SUPPORTED (timing signal that costs or instability erase)", ""]
        L += _table(sorted(bh_only, key=lambda r: r["p"]))
    L += ["", "## Closest to an edge (lowest p, any verdict)", ""]
    L += _table(sorted(real, key=lambda r: r["p"]), 15)
    L += ["", "## By family", "", "| family | tests | positive expectancy | SUPPORTED | survivors |", "|---|---|---|---|---|"]
    for fam in sorted({r["family"] for r in real}):
        s = [r for r in real if r["family"] == fam]
        pos = sum(1 for r in s if (r.get("expectancy_bps") or 0) > 0)
        L.append(f"| {fam} | {len(s)} | {pos} | {sum(r['verdict'] == 'SUPPORTED' for r in s)} | "
                 f"{sum(r['survivor'] for r in s)} |")
    L += ["", "## By asset class", "", "| class | tests | positive expectancy | SUPPORTED | survivors |", "|---|---|---|---|---|"]
    for k in sorted({r["klass"] + "_" + r["tf"] for r in real}):
        s = [r for r in real if r["klass"] + "_" + r["tf"] == k]
        pos = sum(1 for r in s if (r.get("expectancy_bps") or 0) > 0)
        L.append(f"| {k} | {len(s)} | {pos} | {sum(r['verdict'] == 'SUPPORTED' for r in s)} | "
                 f"{sum(r['survivor'] for r in s)} |")
    if placebo is not None:
        ps = sum(r["verdict"] == "SUPPORTED" for r in placebo)
        pv = sum(r["survivor"] for r in placebo)
        rs = sum(r["verdict"] == "SUPPORTED" for r in real)
        L += ["", "## Placebo control (same series, returns shuffled, no structure left)", "",
              f"- Real data: {rs} SUPPORTED of {m}, {len(surv)} survivors",
              f"- Placebo: {ps} SUPPORTED of {len(placebo)}, {pv} survivors",
              "- SUPPORTED counts on placebo are pure false alarms. If real is not clearly above placebo, "
              "treat the real SUPPORTED results as noise."]
    L += ["", "## Data used", ""]
    for name, info in sorted(data_info.items()):
        L.append(f"- {name}: {info['rows']} rows, {info['first']} to {info['last']}, sha256 {info['sha256']}")
    L += ["", "## Limits", "",
          "- Fills are assumed at the bar close. FX daily uses ECB fixings, which are not tradable quotes.",
          "- Gold is proxied by PAXG, a gold-backed token.",
          "- A survivor is a candidate for forward paper testing, not a proven edge."]
    text = "\n".join(L)
    with open(os.path.join(out_dir, "summary.md"), "w") as f:
        f.write(text)
    with open(os.path.join(out_dir, "results.json"), "w") as f:
        json.dump({"plan": plan, "real": real, "placebo": placebo, "data": data_info}, f, indent=1, default=str)
    return text


def run_study(data_dir: str, out_root: str, jobs: int = 2, with_placebo: bool = True,
              universe: Optional[List[Dict]] = None, families: Optional[List[str]] = None,
              n_sims: int = N_SIMS, failures: Optional[List[str]] = None) -> str:
    universe = universe or build_universe()
    families = families or list(build_grids())
    present = [u for u in universe if os.path.exists(os.path.join(data_dir, u["file"]))]
    if not present:
        raise SystemExit(f"no data files found in {data_dir}; run the fetch step first")
    plan = plan_dict(present, build_grids())
    data_info = {u["name"]: ds.file_fingerprint(os.path.join(data_dir, u["file"])) for u in present}
    print(f"Plan {plan['hash']}: {len(present)} series x {len(families)} families")
    real = run_all_series(present, data_dir, families, jobs, False, n_sims)
    placebo = run_all_series(present, data_dir, families, jobs, True, n_sims) if with_placebo else None
    out_dir = os.path.join(out_root, datetime.now(timezone.utc).strftime("%Y%m%d_%H%M"))
    text = write_report(real, placebo, plan, data_info, out_dir, failures or [])
    print(f"\nWrote {out_dir}/summary.md and results.json\n")
    return text

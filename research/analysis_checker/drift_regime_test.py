#!/usr/bin/env python3
"""
Drift Switch regime rule: does following the current drift make money after Deriv's spread?

Deriv's Drift Switching indices (DSI10, DSI20, DSI30) move between bullish, bearish and sideways regimes
that last 10, 20 or 30 minutes on average. If a regime can be recognised early enough from trailing prices,
riding it should pay. The one published system that survived serious testing on these indices does exactly
that, with no live record. This replays that rule on Deriv's own 1 minute candles and judges it with the
same honesty rules as the rest of the checker.

THE RULE (decided before looking at any data)
    z      = sum of the last L one-minute log returns / (sigma x sqrt(L))
             sigma = standard deviation of the last 240 one-minute returns. Trailing data only.
    enter  when |z| >= K at a bar close, in the direction of z, at the NEXT bar's open
    exit   when z changes sign (at the next open), or after H bars (time stop), or at a hard stop
    stop   3 x sigma x sqrt(H) from the entry price; a gap through it fills at the bar's open
    size   one position per symbol, one at a time
    grid   L in {10, 20, 30}, K in {1.5, 2.0, 2.5}; H is the regime average of the index (10, 20 or 30)
    cost   --spread-bps round trip (default 9), and every result again at +50% spread

HOW IT IS JUDGED
    1. Walk-forward. 8 weeks to pick the best grid variant, the next 4 weeks to trade it unseen, then roll
       forward 4 weeks. Only the unseen weeks count. Picking the best of 9 in-sample costs nothing here.
    2. Random-entry comparison (the coin flip). Random bars, random side, the same hold lengths and the same
       stop rule, the same spread. p = chance random entries average at least as well.
    3. Benjamini-Yekutieli across the symbols tested, so three tries do not make one lucky hit look real.
    4. Profit in each third of the unseen trades, and the +50% spread run, must hold up.
    5. A locked holdout: the last 3 weeks are never used unless you pass --open-holdout. Opening it is
       recorded in data/drift_holdout_log.json. Open each window once; a second look is not a test.

    python3 research/analysis_checker/drift_regime_test.py
    python3 research/analysis_checker/drift_regime_test.py DSI20 --pages 80 --spread-bps 9
    python3 research/analysis_checker/drift_regime_test.py DSI10 --csv my_dsi10_m1.csv
    python3 research/analysis_checker/drift_regime_test.py --open-holdout

Check the symbol codes first if a fetch fails: python3 research/analysis_checker/symbols.py --grep drift
No Supabase. Candles are cached in research/analysis_checker/data/.
"""
import argparse
import json
import os
import sys
import time
from typing import Dict, List, Optional, Sequence

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import candles, signal_bridge as sb, trials  # noqa: E402

DEFAULT_SYMBOLS = ["DSI10", "DSI20", "DSI30"]
GRID_L = (10, 20, 30)
GRID_K = (1.5, 2.0, 2.5)
VOL_WIN = 240
STOP_MULT = 3.0
WEEK = 7 * 86400
TRAIN_WEEKS, TEST_WEEKS, HOLDOUT_WEEKS = 8, 4, 3
MIN_TRADES = 100           # fewer unseen trades than this is missing evidence, not a verdict
MIN_TRAIN_TRADES = 30      # a variant needs this many training trades to be picked
P_CLEAR = 0.05
N_SIMS = 4000
HOLDOUT_LOG = os.path.join(sb.DATA_DIR, "drift_holdout_log.json")


def regime_minutes(symbol: str, default: int = 20) -> int:
    """DSI10 -> 10. Anything without a number after DSI gets the default."""
    digits = "".join(ch for ch in symbol.upper().replace("DSI", "", 1) if ch.isdigit())
    return int(digits) if symbol.upper().startswith("DSI") and digits else default


# ---------------------------------------------------------------- signal

def drift_z(close: np.ndarray, lookback: int, vol_win: int = VOL_WIN):
    """z[i] uses closes up to and including bar i only. Returns (z, sigma); NaN until enough history."""
    c = np.asarray(close, float)
    n = len(c)
    r = np.full(n, np.nan)
    r[1:] = np.diff(np.log(c))
    z = np.full(n, np.nan)
    sig = np.full(n, np.nan)
    if n <= vol_win + 1:
        return z, sig
    rr = np.nan_to_num(r)
    cs = np.concatenate([[0.0], np.cumsum(rr)])
    cs2 = np.concatenate([[0.0], np.cumsum(rr * rr)])
    idx = np.arange(vol_win, n)                  # window of returns r[i-vol_win+1 .. i], all defined
    s1 = cs[idx + 1] - cs[idx + 1 - vol_win]
    s2 = cs2[idx + 1] - cs2[idx + 1 - vol_win]
    var = np.maximum(s2 / vol_win - (s1 / vol_win) ** 2, 0.0) * vol_win / (vol_win - 1)
    sig[idx] = np.sqrt(var)
    srun = cs[idx + 1] - cs[idx + 1 - lookback]
    with np.errstate(divide="ignore", invalid="ignore"):
        z[idx] = np.where(sig[idx] > 0, srun / (sig[idx] * np.sqrt(lookback)), np.nan)
    return z, sig


# ---------------------------------------------------------------- one trade

def play_trade(d, i_sig: int, side: float, hold: int, stop_log: float, z=None) -> Optional[Dict]:
    """Signal at the close of bar i_sig. Enter at open[i_sig+1]. Returns gross return and exit details.
    With z given, a sign flip of z at a bar close exits at the next open (the rule). Without it (the random
    comparison) only the time stop and the hard stop apply."""
    o, h, lo, c = d["open"], d["high"], d["low"], d["close"]
    n = len(o)
    e = i_sig + 1
    if e + hold >= n:
        return None
    entry = o[e]
    stop = entry * np.exp(-side * stop_log)
    for j in range(e, e + hold):
        if side > 0 and lo[j] <= stop:
            px = min(o[j], stop) if j > e else stop
            return {"e": e, "x": j, "gross": side * (px / entry - 1), "why": "stop"}
        if side < 0 and h[j] >= stop:
            px = max(o[j], stop) if j > e else stop
            return {"e": e, "x": j, "gross": side * (px / entry - 1), "why": "stop"}
        if z is not None and j < e + hold - 1 and np.isfinite(z[j]) and z[j] * side < 0:
            return {"e": e, "x": j + 1, "gross": side * (o[j + 1] / entry - 1), "why": "flip"}
    x = e + hold
    return {"e": e, "x": x, "gross": side * (o[x] / entry - 1), "why": "time"}


# ---------------------------------------------------------------- the rule over a window

def run_rule(d, z, sig, k: float, hold: int, cost: float, lo_i: int = 0, hi_i: Optional[int] = None,
             stop_mult: float = STOP_MULT) -> Dict[str, np.ndarray]:
    """Trades whose signal bar lies in [lo_i, hi_i) and whose exit is before hi_i. One at a time."""
    n = len(d["close"])
    hi_i = n if hi_i is None else min(hi_i, n)
    cand = np.nonzero(np.isfinite(z) & (np.abs(z) >= k))[0]
    cand = cand[(cand >= lo_i) & (cand < hi_i)]
    out = {"sig": [], "e": [], "x": [], "side": [], "gross": [], "why": [], "hold": [], "stop_log": []}
    nxt = lo_i
    while True:
        p = np.searchsorted(cand, nxt)
        if p >= len(cand):
            break
        i = int(cand[p])
        side = 1.0 if z[i] > 0 else -1.0
        stop_log = stop_mult * sig[i] * np.sqrt(hold)
        t = play_trade(d, i, side, hold, stop_log, z)
        if t is None or t["x"] >= hi_i:
            break
        for key, v in (("sig", i), ("e", t["e"]), ("x", t["x"]), ("side", side), ("gross", t["gross"]),
                       ("why", t["why"]), ("hold", t["x"] - t["e"]), ("stop_log", stop_log)):
            out[key].append(v)
        nxt = t["x"]                      # the next signal must come at or after the exit bar's open
    res = {key: np.array(v) for key, v in out.items()}
    res["net"] = res["gross"] - cost if len(res["gross"]) else np.array([])
    return res


def random_pool(d, sig, trades: Dict[str, np.ndarray], cost: float, lo_i: int, hi_i: int, size: int = 20000,
                seed: int = 11, hold: int = 20, stop_mult: float = STOP_MULT) -> np.ndarray:
    """Random bars, random side, hold lengths drawn from the rule's own trades, the same stop rule
    (stop_mult x sigma x sqrt(hold) at the entry bar), the same cost."""
    if len(trades["hold"]) == 0:
        return np.array([])
    rng = np.random.default_rng(seed)
    holds = np.maximum(trades["hold"].astype(int), 1)
    ok = np.nonzero(np.isfinite(sig) & (sig > 0))[0]
    ok = ok[(ok >= lo_i) & (ok < hi_i - int(holds.max()) - 2)]
    if len(ok) == 0:
        return np.array([])
    pool = []
    for _ in range(size):
        i = int(ok[rng.integers(len(ok))])
        h_ = int(holds[rng.integers(len(holds))])
        side = 1.0 if rng.random() < 0.5 else -1.0
        t = play_trade(d, i, side, h_, stop_mult * sig[i] * np.sqrt(hold))
        if t is not None:
            pool.append(t["gross"] - cost)
    return np.array(pool)


# ---------------------------------------------------------------- statistics

def profile(net: np.ndarray) -> Dict[str, float]:
    if len(net) == 0:
        return {"n": 0}
    w, l_ = net[net > 0], net[net <= 0]
    cum = np.cumsum(net)
    return {"n": int(len(net)), "exp_bps": float(net.mean() * 1e4), "win": float((net > 0).mean()),
            "avg_win_bps": float(w.mean() * 1e4) if len(w) else 0.0,
            "avg_loss_bps": float(l_.mean() * 1e4) if len(l_) else 0.0,
            "pf": float(w.sum() / -l_.sum()) if len(l_) and l_.sum() < 0 else float("inf"),
            "max_dd_bps": float(np.max(np.maximum.accumulate(np.concatenate([[0.0], cum]))
                                       - np.concatenate([[0.0], cum])) * 1e4)}


def verdict(n: int, exp_bps: float, p: float, parts: Sequence[float], stress_bps: float, by_ok: bool) -> str:
    if n < MIN_TRADES:
        return "TOO FEW TRADES"
    if exp_bps <= 0:
        return "NOT PROFITABLE"
    stable = sum(1 for v in parts if v > 0) >= 2
    if p <= P_CLEAR and by_ok and stable and stress_bps > 0:
        return "CLEARED"
    if p <= 0.25:
        return "PROMISING, NOT CONFIRMED"
    return "NO BETTER THAN CHANCE"


# ---------------------------------------------------------------- windows

def split_windows(epoch: np.ndarray, train_w: int = TRAIN_WEEKS, test_w: int = TEST_WEEKS,
                  holdout_w: int = HOLDOUT_WEEKS):
    """Returns (folds, holdout). folds: list of (train_lo, train_hi, test_lo, test_hi) bar indices.
    holdout: (lo, hi). Nothing in a fold reaches into the holdout."""
    ep = np.asarray(epoch, float)
    n = len(ep)
    hold_start_t = ep[-1] - holdout_w * WEEK
    hold_lo = int(np.searchsorted(ep, hold_start_t))
    folds = []
    t0 = ep[0] + VOL_WIN * 60
    while True:
        tr_lo = int(np.searchsorted(ep, t0))
        tr_hi = int(np.searchsorted(ep, t0 + train_w * WEEK))
        te_hi = int(np.searchsorted(ep, t0 + (train_w + test_w) * WEEK))
        if te_hi > hold_lo or tr_hi >= n:
            break
        folds.append((tr_lo, tr_hi, tr_hi, te_hi))
        t0 += test_w * WEEK
    return folds, (hold_lo, n)


# ---------------------------------------------------------------- one symbol

def evaluate(d, symbol: str, spread_bps: float, hold: Optional[int] = None, open_holdout: bool = False,
             seed: int = 7) -> Dict:
    hold = hold or regime_minutes(symbol)
    cost, cost2 = spread_bps / 1e4, 1.5 * spread_bps / 1e4
    ep = d["epoch"]
    zs = {L: drift_z(d["close"], L) for L in GRID_L}
    grid = [(L, K) for L in GRID_L for K in GRID_K]
    folds, (hold_lo, hold_hi) = split_windows(ep)
    res = {"symbol": symbol, "bars": int(len(ep)), "start": float(ep[0]), "end": float(ep[-1]), "hold": hold,
           "spread_bps": spread_bps, "folds": [], "variants": len(grid)}

    # in-sample table over everything before the holdout, for information only
    table = []
    for L, K in grid:
        z, sig = zs[L]
        t = run_rule(d, z, sig, K, hold, cost, 0, hold_lo)
        table.append({"L": L, "K": K, **profile(t["net"])})
    res["in_sample"] = table

    oos = {"net": [], "net2": [], "epoch": [], "pool": [], "why": [], "rows": []}
    for f_no, (a, b, c_, e_) in enumerate(folds):
        best, best_exp = None, -np.inf
        for L, K in grid:
            z, sig = zs[L]
            t = run_rule(d, z, sig, K, hold, cost, a, b)
            if len(t["net"]) >= MIN_TRAIN_TRADES and t["net"].mean() > best_exp:
                best, best_exp = (L, K), t["net"].mean()
        if best is None:
            res["folds"].append({"fold": f_no, "pick": None, "test_n": 0})
            continue
        L, K = best
        z, sig = zs[L]
        t = run_rule(d, z, sig, K, hold, cost, c_, e_)
        pool = random_pool(d, sig, t, cost, c_, e_, size=4000, seed=seed + f_no, hold=hold)
        res["folds"].append({"fold": f_no, "pick": best, "train_bps": float(best_exp * 1e4), "test_n": len(t["net"]),
                             "test_bps": float(t["net"].mean() * 1e4) if len(t["net"]) else 0.0,
                             "test_start": float(ep[c_]), "test_end": float(ep[min(e_, len(ep)) - 1])})
        oos["net"].append(t["net"])
        oos["net2"].append(t["gross"] - cost2 if len(t["gross"]) else np.array([]))
        oos["epoch"].append(ep[t["e"].astype(int)] if len(t["e"]) else np.array([]))
        oos["why"].append(t["why"])
        oos["pool"].append(pool)
        for k in range(len(t["net"])):
            oos["rows"].append((int(ep[int(t["e"][k])]), int(ep[int(t["x"][k])]), int(t["side"][k]), L, K,
                                t["why"][k], round(float(t["net"][k]) * 1e4, 3)))

    cat = lambda xs: np.concatenate(xs) if xs else np.array([])  # noqa: E731
    net, net2, tep, pool = cat(oos["net"]), cat(oos["net2"]), cat(oos["epoch"]), cat(oos["pool"])
    why = cat([np.asarray(w, dtype=object) for w in oos["why"]]) if oos["why"] else np.array([])
    res["oos"] = profile(net)
    res["oos_net"] = net
    # What this sample could have seen. A null result means nothing without it: "no effect" and "too small a
    # sample to find one" look identical in the average, and only this line tells them apart.
    if len(net) >= 2:
        sd_bps = float(np.std(net, ddof=1) * 1e4)
        res["detectable_bps"] = 1.96 * sd_bps / np.sqrt(len(net))
        res["need_n_for_5bps"] = int(np.ceil((1.96 * sd_bps / 5.0) ** 2))
    else:
        res["detectable_bps"] = float("nan")
        res["need_n_for_5bps"] = 0
    res["rows"] = oos["rows"]
    res["stress_bps"] = float(net2.mean() * 1e4) if len(net2) else 0.0
    res["rand_bps"] = float(pool.mean() * 1e4) if len(pool) else 0.0
    res["p"] = sb.p_vs_random(net, pool, N_SIMS, seed) if len(net) and len(pool) else 1.0
    res["thirds_bps"] = [v * 1e4 for v in sb.thirds(net, tep)] if len(net) >= 3 else []
    res["exits"] = {w: int(np.sum(why == w)) for w in ("flip", "time", "stop")} if len(why) else {}

    if open_holdout and folds:
        # the variant picked most often by the walk-forward goes into the holdout, unchanged
        picks = [f["pick"] for f in res["folds"] if f.get("pick")]
        if picks:
            L, K = max(set(picks), key=picks.count)
            z, sig = zs[L]
            t = run_rule(d, z, sig, K, hold, cost, hold_lo, hold_hi)
            pool_h = random_pool(d, sig, t, cost, hold_lo, hold_hi, size=4000, seed=seed + 99, hold=hold)
            res["holdout"] = {"pick": (L, K), **profile(t["net"]),
                              "p": sb.p_vs_random(t["net"], pool_h, N_SIMS, seed) if len(t["net"]) and len(pool_h) else 1.0,
                              "start": float(ep[hold_lo]) if hold_lo < len(ep) else 0.0, "end": float(ep[-1])}
    return res


# ---------------------------------------------------------------- holdout log

def log_holdout(symbol: str, start: float, end: float, path: Optional[str] = None) -> int:
    """Records an opened holdout window. Returns how many earlier openings overlap it."""
    path = path or HOLDOUT_LOG
    try:
        with open(path) as f:
            log = json.load(f)
    except Exception:
        log = []
    seen = sum(1 for e in log if e.get("symbol") == symbol and e.get("end", 0) > start and e.get("start", 0) < end)
    log.append({"t": int(time.time()), "symbol": symbol, "start": start, "end": end})
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            json.dump(log, f)
    except Exception:
        pass
    return seen


# ---------------------------------------------------------------- report

def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def format_result(r: Dict) -> str:
    L = [f"{r['symbol']}  {r['bars']} one-minute bars, {_day(r['start'])} to {_day(r['end'])}.  "
         f"Time stop {r['hold']} bars, spread {r['spread_bps']:.1f} bps round trip."]
    if not r["folds"]:
        L.append("Not enough history for one 8 week + 4 week walk-forward step before the 3 week holdout. "
                 "Fetch more pages (each page is about 3.5 days of minutes).")
        return "\n".join(L)
    L.append("")
    L.append("WALK-FORWARD (pick on 8 weeks, trade the next 4 unseen)")
    for f in r["folds"]:
        if not f.get("pick"):
            L.append(f"  step {f['fold'] + 1}: no variant had {MIN_TRAIN_TRADES} training trades, skipped")
            continue
        L.append(f"  step {f['fold'] + 1}: picked L={f['pick'][0]} K={f['pick'][1]} (training {f['train_bps']:+.2f} bps)"
                 f" -> unseen {_day(f['test_start'])} to {_day(f['test_end'])}: {f['test_n']} trades, {f['test_bps']:+.2f} bps")
    o = r["oos"]
    L.append("")
    if o["n"] == 0:
        L.append("No unseen trades.")
    else:
        L.append(f"UNSEEN TRADES  {o['n']}   average {o['exp_bps']:+.2f} bps   random entries {r['rand_bps']:+.2f} bps   "
                 f"p = {r['p']:.4f}")
        L.append(f"  win {o['win'] * 100:.0f}%   avg win {o['avg_win_bps']:+.1f} bps   avg loss {o['avg_loss_bps']:+.1f} bps   "
                 f"profit factor {o['pf']:.2f}   max drawdown {o['max_dd_bps']:.0f} bps")
        L.append(f"  by thirds of time: " + ", ".join(f"{v:+.2f}" for v in r["thirds_bps"]) + " bps"
                 f"   at +50% spread: {r['stress_bps']:+.2f} bps")
        L.append(f"  this sample can only detect an effect above {r['detectable_bps']:.2f} bps; "
                 f"{r['need_n_for_5bps']} unseen trades would be needed to resolve +5 bps")
        if r["exits"]:
            L.append(f"  exits: {r['exits'].get('flip', 0)} on a drift flip, {r['exits'].get('time', 0)} on the time stop, "
                     f"{r['exits'].get('stop', 0)} on the hard stop")
    L.append(f"VERDICT  {r['verdict']}")
    if r["verdict"] == "TOO FEW TRADES":
        L.append(f"  {o['n']} unseen trades, {MIN_TRADES} needed. This is missing evidence, not a negative "
                 f"result. Fetch more pages and re-run.")
    if r["verdict"] == "NOT PROFITABLE" and r["p"] <= P_CLEAR:
        L.append("  The rule beats random entries, so the regimes are real, but what it catches is smaller than the spread.")
    if "holdout" in r:
        h = r["holdout"]
        L.append("")
        L.append(f"HOLDOUT (opened)  {_day(h['start'])} to {_day(h['end'])}, L={h['pick'][0]} K={h['pick'][1]}: "
                 + (f"{h['n']} trades, {h['exp_bps']:+.2f} bps, p = {h['p']:.4f}, profit factor {h['pf']:.2f}"
                    if h["n"] else "no trades"))
        if r.get("holdout_seen"):
            L.append(f"  This window overlaps {r['holdout_seen']} earlier opening(s). It is no longer a clean test.")
    L.append("")
    L.append("In-sample grid, everything before the holdout (information only, chosen with hindsight):")
    L.append("    L    K   trades   avg bps   win   PF")
    for t in r["in_sample"]:
        if t["n"]:
            L.append(f"  {t['L']:>3}  {t['K']:.1f}  {t['n']:>7}  {t['exp_bps']:>+8.2f}  {t['win'] * 100:>3.0f}%  {t['pf']:.2f}")
        else:
            L.append(f"  {t['L']:>3}  {t['K']:.1f}        0")
    return "\n".join(L)


def save_trades(r: Dict, cache_dir: Optional[str] = None) -> str:
    cache_dir = cache_dir or sb.DATA_DIR
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, f"drift_regime_{r['symbol']}_trades.csv")
    with open(path, "w") as f:
        f.write("entry_epoch,exit_epoch,side,L,K,exit_reason,net_bps\n")
        for row in r["rows"]:
            f.write(",".join(str(v) for v in row) + "\n")
    return path


# ---------------------------------------------------------------- main

def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Drift Switch regime rule, walk-forward, against random entries.")
    ap.add_argument("symbols", nargs="*", help="Deriv codes, default DSI10 DSI20 DSI30")
    ap.add_argument("--pages", type=int, default=60, help="pages of 5000 one-minute candles (about 3.5 days each)")
    ap.add_argument("--spread-bps", type=float, default=9.0, help="round trip cost in bps (default 9)")
    ap.add_argument("--hold", type=int, default=0, help="time stop in bars (default: the index's regime average)")
    ap.add_argument("--csv", help="local one-minute OHLC file with epoch, for a single symbol")
    ap.add_argument("--open-holdout", action="store_true", help="test the last 3 weeks once and log it")
    ap.add_argument("--risk", action="store_true", help="add the trade-order shuffle at several leverages")
    a = ap.parse_args(argv)

    syms = a.symbols or DEFAULT_SYMBOLS
    if a.csv and len(syms) != 1:
        ap.error("--csv needs exactly one symbol name")
    results = []
    for s in syms:
        try:
            if a.csv:
                d, note = candles.load_ohlc_csv(a.csv), ""
            else:
                d, note = sb.minute_candles(s, a.pages)
        except Exception as e:
            print(f"{s}: could not get candles ({e}). Check the code with symbols.py --grep drift.\n")
            continue
        if note:
            print(f"{s}: {note}")
        r = evaluate(d, s, a.spread_bps, a.hold or None, a.open_holdout)
        if "holdout" in r:
            r["holdout_seen"] = log_holdout(s, r["holdout"]["start"], r["holdout"]["end"])
        results.append(r)

    if not results:
        return
    n_var = sum(r["variants"] for r in results)
    trials.record("drift_regime", n_var)
    ps = [r["p"] for r in results]
    by = sb.benjamini_yekutieli(ps, q=0.10)
    for r, ok in zip(results, by):
        o = r["oos"]
        r["verdict"] = verdict(o.get("n", 0), o.get("exp_bps", 0.0), r["p"], r["thirds_bps"], r["stress_bps"], ok)
        print(format_result(r))
        if r["rows"]:
            print(f"Unseen trades saved to {save_trades(r)}")
        if a.risk and o.get("n", 0) >= 30:
            from analysis_checker import risk_sim
            print()
            print(risk_sim.report(r["oos_net"], label=r["symbol"]))
        print()
    print(f"{len(results)} symbol(s) x {len(GRID_L) * len(GRID_K)} variants; "
          f"Benjamini-Yekutieli across symbols at q = 0.10.")
    print(trials.line())


if __name__ == "__main__":
    main()

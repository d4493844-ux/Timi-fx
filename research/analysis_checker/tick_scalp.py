#!/usr/bin/env python3
"""
Tick-level scalp tester: "watch the last L seconds, trade the next H seconds".

For one symbol it downloads Deriv ticks and tests a small, pre-declared grid of variants:
  lookback L = 3 s, hold H = 3 and 5 s, entry delay d = 0, 1, 2 s (your real execution delay),
  follow the last move or fade it, with or without a volatility gate (only trade the larger moves).
One trade at a time. Every trade pays the spread. Each variant is compared with random entries
(random times, random direction, same cost) and the result also shows what scared you: the average win,
the average loss, the worst loss, the longest losing streak and the deepest drawdown.

  python3 research/analysis_checker/tick_scalp.py R_75
  python3 research/analysis_checker/tick_scalp.py frxEURUSD --pages 60 --cost-bps 1.5
  python3 research/analysis_checker/tick_scalp.py BOOM500 --stop-bps 8     # hard stop per trade

A variant is CLEARED only when ALL are true: at least 300 trades, positive average after cost, beats random
entries (p at most 0.05 after correcting for the number of variants), profitable in 2 of 3 time thirds,
and still profitable when the spread is doubled.
"""
import argparse
import asyncio
import json
import os
import sys
import time
from typing import Dict, List, Optional

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import deriv_history, signal_bridge, trials  # noqa: E402

LOOKBACK = 3.0
HOLDS = (3.0, 5.0)
DELAYS = (0.0, 1.0, 2.0)
GATES = (0.0, 0.6)          # quantile of |move| below which no trade is taken (0 = no gate)
MIN_TRADES = 300
P_CLEAR = 0.05
N_SIMS = 4000
DATA_DIR = deriv_history.CACHE_DIR


# ---------------------------------------------------------------- data

async def _fetch_ticks_one(url: str, symbol: str, pages: int) -> Dict[str, np.ndarray]:
    import websockets
    prices: Dict[float, float] = {}
    async with websockets.connect(url, ping_interval=None, open_timeout=20) as ws:
        end: object = "latest"
        prev_earliest = None
        for page_no in range(pages):
            tries = 0
            while True:
                await asyncio.sleep(deriv_history.PAGE_DELAY)
                await ws.send(json.dumps({"ticks_history": symbol, "adjust_start_time": 1, "count": 5000,
                                          "end": end, "style": "ticks"}))
                while True:
                    msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=25))
                    if "error" in msg or "history" in msg:
                        break
                if "history" in msg:
                    break
                text = msg["error"].get("message", "Deriv error")
                if "rate limit" in text.lower() and tries < deriv_history.RATE_RETRIES:
                    tries += 1
                    await asyncio.sleep(deriv_history.RATE_WAIT)
                    continue
                raise RuntimeError(text)
            h = msg["history"]
            times, px = h.get("times", []), h.get("prices", [])
            if not times:
                break
            for t, p in zip(times, px):
                prices[float(t)] = float(p)
            earliest = float(times[0])
            if prev_earliest is not None and earliest >= prev_earliest:
                break
            prev_earliest = earliest
            end = int(earliest) - 1
            if deriv_history.PROGRESS and (page_no + 1) % 10 == 0:
                deriv_history.PROGRESS(len(prices), page_no + 1)
    ks = sorted(prices)
    return {"t": np.array(ks), "p": np.array([prices[k] for k in ks])}


async def _fetch_ticks(symbol: str, pages: int):
    errors = []
    urls = [os.environ["TIMI_DERIV_URL"]] if os.environ.get("TIMI_DERIV_URL") else deriv_history.URLS
    for url in urls:
        try:
            return await _fetch_ticks_one(url, symbol, pages)
        except Exception as e:
            errors.append(f"{url.split('/')[2]}: {e}")
    raise RuntimeError("; ".join(errors))


def load_ticks(symbol: str, pages: int, cache_dir: str = DATA_DIR, fetcher=None, max_age: int = 3600):
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, f"{symbol}_ticks.csv")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age:
        a = np.loadtxt(path, delimiter=",", skiprows=1)
        return {"t": a[:, 0], "p": a[:, 1]}
    fetcher = fetcher or (lambda s, p: asyncio.run(_fetch_ticks(s, p)))
    d = fetcher(symbol, pages)
    if len(d["t"]) < 2000:
        raise RuntimeError(f"only {len(d['t'])} ticks came back")
    np.savetxt(path, np.column_stack([d["t"], d["p"]]), delimiter=",", header="epoch,price", comments="", fmt="%.6f")
    return d


# ---------------------------------------------------------------- simulation

def candidates(t: np.ndarray, p: np.ndarray, lookback: float, hold: float, delay: float):
    """For every tick: last move over `lookback`, entry index after `delay`, exit index after `hold`."""
    n = len(t)
    j = np.searchsorted(t, t - lookback, side="right") - 1
    ok = (j >= 0) & ((t - t[j]) <= lookback + 1.5)
    e = np.searchsorted(t, t + delay, side="left")
    x_t = np.where(e < n, t[np.minimum(e, n - 1)] + hold, np.inf)
    x = np.searchsorted(t, x_t, side="left")
    ok &= (e < n) & (x < n)
    move = (p - p[np.where(ok, j, 0)]) / p
    return ok, move, e, x


def trade_returns(p, e, x, side, cost_frac, stop_frac: Optional[float]):
    """Net return (fraction of entry) of trades entering at index e and exiting at index x."""
    entry = p[e]
    gross = side * (p[x] - entry) / entry
    if stop_frac:
        for k in range(len(e)):        # first touch of the hard stop on the way
            seg = side[k] * (p[e[k]:x[k] + 1] - entry[k]) / entry[k]
            hit = np.nonzero(seg <= -stop_frac)[0]
            if hit.size:
                gross[k] = seg[hit[0]]      # filled at the first tick past the stop, so a spike gaps through it
    return gross - cost_frac


def pick_sequential(idx: np.ndarray, t: np.ndarray, e: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Greedy one-trade-at-a-time: skip signals that fire while the previous trade is still open."""
    keep, free_at = [], -np.inf
    for k in idx:
        if t[e[k]] >= free_at:
            keep.append(k)
            free_at = t[x[k]]
    return np.array(keep, int)


def payoff_profile(net: np.ndarray) -> Dict[str, float]:
    if len(net) == 0:
        return {}
    wins, losses = net[net > 0], net[net <= 0]
    cum = np.cumsum(net)
    dd = float(np.max(np.maximum.accumulate(cum) - cum)) if len(cum) else 0.0
    streak = best = 0
    for v in net:
        streak = streak + 1 if v <= 0 else 0
        best = max(best, streak)
    return {"win": float((net > 0).mean()), "avg_win_bps": float(wins.mean() * 1e4) if len(wins) else 0.0,
            "avg_loss_bps": float(losses.mean() * 1e4) if len(losses) else 0.0,
            "worst_bps": float(net.min() * 1e4), "max_dd_bps": dd * 1e4, "streak": int(best)}


def run_variant(d, lookback, hold, delay, mode, gate_q, cost_frac, stop_frac=None, seed=3) -> Dict:
    t, p = d["t"], d["p"]
    ok, move, e, x = candidates(t, p, lookback, hold, delay)
    mv = np.abs(move)
    thr = np.quantile(mv[ok & (mv > 0)], gate_q) if gate_q > 0 and np.any(ok & (mv > 0)) else 0.0
    if mode in ("short", "long"):
        sig = np.nonzero(ok)[0]
        side_all = np.full(len(t), -1.0 if mode == "short" else 1.0)
    else:
        sig = np.nonzero(ok & (mv > thr) & (mv > 0))[0]
        side_all = np.sign(move) * (1 if mode == "follow" else -1)
    chosen = pick_sequential(sig, t, e, x)
    res = {"lookback": lookback, "hold": hold, "delay": delay, "mode": mode, "gate": gate_q, "n": len(chosen)}
    if len(chosen) == 0:
        res.update({"exp_bps": 0.0, "p": 1.0, "thirds_bps": [], "exp2_bps": 0.0, "profile": {}})
        return res
    net = trade_returns(p, e[chosen], x[chosen], side_all[chosen], cost_frac, stop_frac)
    net2 = trade_returns(p, e[chosen], x[chosen], side_all[chosen], 2 * cost_frac, stop_frac)
    # random entries: every valid tick, random direction, same cost
    rng = np.random.default_rng(seed)
    pool_idx = np.nonzero(ok)[0]
    if len(pool_idx) > 60000:
        pool_idx = np.sort(rng.choice(pool_idx, 60000, replace=False))
    rs = rng.choice(np.array([-1.0, 1.0]), len(pool_idx))
    pool = trade_returns(p, e[pool_idx], x[pool_idx], rs, cost_frac, stop_frac)
    sims = pool[rng.integers(0, len(pool), size=(N_SIMS, len(net)))].mean(1)
    pval = float((np.sum(sims >= net.mean()) + 1) / (N_SIMS + 1))
    parts = [float(v.mean() * 1e4) for v in np.array_split(net, 3)] if len(net) >= 3 else []
    res.update({"exp_bps": float(net.mean() * 1e4), "rand_bps": float(pool.mean() * 1e4), "p": pval,
                "thirds_bps": parts, "exp2_bps": float(net2.mean() * 1e4), "profile": payoff_profile(net)})
    return res


def verdict(r: Dict, bh_ok: bool) -> str:
    if r["n"] < MIN_TRADES:
        return "TOO FEW TRADES"
    if r["exp_bps"] <= 0:
        return "NOT PROFITABLE"
    stable = sum(1 for v in r["thirds_bps"] if v > 0) >= 2
    if r["p"] <= P_CLEAR and bh_ok and stable and r["exp2_bps"] > 0:
        return "CLEARED"
    if r["p"] <= 0.25:
        return "PROMISING, NOT CONFIRMED"
    return "NO BETTER THAN CHANCE"


def run_grid(d, cost_frac, stop_frac=None, record=True) -> List[Dict]:
    out = []
    for hold in HOLDS:
        for delay in DELAYS:
            for mode in ("follow", "fade"):
                for gate in GATES:
                    out.append(run_variant(d, LOOKBACK, hold, delay, mode, gate, cost_frac, stop_frac))
            for mode in ("short", "long"):      # fixed direction, no signal: the small-win large-loss shape
                out.append(run_variant(d, LOOKBACK, hold, delay, mode, 0.0, cost_frac, stop_frac))
    elig = [r for r in out if r["n"] >= MIN_TRADES]
    flags = dict(zip(map(id, elig), signal_bridge.benjamini_yekutieli([r["p"] for r in elig]))) if elig else {}
    if record:
        trials.record("tick scalp variants", len(out))
    for r in out:
        r["verdict"] = verdict(r, flags.get(id(r), False))
    return sorted(out, key=lambda r: r["p"])


def format_grid(symbol: str, d, cost_frac: float, res: List[Dict], stop_frac=None) -> str:
    span_h = (d["t"][-1] - d["t"][0]) / 3600
    med_gap = float(np.median(np.diff(d["t"])))
    lines = [f"TICK SCALP TEST  {symbol}", f"{len(d['t'])} ticks over {span_h:.1f} hours, median gap {med_gap:.2f} s",
             f"cost per trade {cost_frac * 1e4:.1f} bps round trip" + (f", hard stop {stop_frac * 1e4:.0f} bps" if stop_frac else ", no stop"),
             f"CLEARED: {sum(1 for r in res if r['verdict'] == 'CLEARED')} of {len(res)} variants", "",
             "hold delay mode   gate  trades  win%  exp bps  random  p      x2cost  verdict"]
    for r in res:
        lines.append(f"{r['hold']:>3.0f}s {r['delay']:>3.0f}s {r['mode']:<6} {r['gate']:<4.1f} {r['n']:>7}  "
                     f"{r.get('profile', {}).get('win', 0) * 100:4.0f}  {r['exp_bps']:7.2f}  {r.get('rand_bps', 0):6.2f}  "
                     f"{r['p']:.3f}  {r['exp2_bps']:6.2f}  {r['verdict']}")
    best = next((r for r in res if r["n"] >= MIN_TRADES and r.get("profile")), None)
    if best:
        pr = best["profile"]
        lines += ["", "Payoff shape of the lowest-p variant with enough trades:",
                  f"  average win {pr['avg_win_bps']:+.2f} bps, average loss {pr['avg_loss_bps']:+.2f} bps, worst single trade {pr['worst_bps']:+.1f} bps",
                  f"  longest losing streak {pr['streak']}, deepest drawdown {pr['max_dd_bps']:.0f} bps of summed returns"]
    for r in res:
        if r["mode"] in ("short", "long") and r["hold"] == HOLDS[-1] and r["delay"] == 0 and r.get("profile"):
            pr = r["profile"]
            lines += ["", f"Always {r['mode']}, hold {r['hold']:.0f}s, no signal: win {pr['win'] * 100:.0f}%, "
                      f"avg win {pr['avg_win_bps']:+.2f} bps, avg loss {pr['avg_loss_bps']:+.2f} bps, worst {pr['worst_bps']:+.1f} bps, "
                      f"longest losing streak {pr['streak']}, net per trade {r['exp_bps']:+.2f} bps"]
    lines += ["", "gate 0.6 = only trade the largest 40% of moves. x2cost = average if the spread were doubled.",
              "CLEARED needs 300+ trades, positive after cost, p at most 0.05 after the Benjamini-Yekutieli correction for the variants, profit in",
              "2 of 3 time thirds, and still positive at double the cost. This tests the past on this tick history only.",
              "", trials.line()]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("symbol")
    ap.add_argument("--pages", type=int, default=40, help="pages of 5000 ticks, newest first")
    ap.add_argument("--cost-bps", type=float, default=None, help="round trip cost, default from the symbol")
    ap.add_argument("--stop-bps", type=float, default=None, help="hard stop per trade in bps")
    a = ap.parse_args(argv)
    sym = signal_bridge.to_deriv(a.symbol)
    deriv_history.PROGRESS = lambda n, pg: print(f"  {sym}: page {pg}, {n} ticks", flush=True)
    d = load_ticks(sym, a.pages)
    ref = float(np.mean(d["p"]))
    cost = a.cost_bps / 1e4 if a.cost_bps is not None else signal_bridge.cost_fraction(sym, ref)
    stop = a.stop_bps / 1e4 if a.stop_bps else None
    print(format_grid(sym, d, cost, run_grid(d, cost, stop), stop))


if __name__ == "__main__":
    main()

"""
TIMI null engine v2.

Question it answers: "Does this strategy do better than a random entry would,
after costs, on data it was not tuned on?"

Design rules (each one fixes a failure of the old suite):
  1. One position at a time. Trades are the intervals where the position is
     constant, so a single price move is never counted twice.
  2. The coin-flip comparison is a random-entry test: same number of trades,
     same direction, same holding time, random start time. If random entries
     do as well, the strategy has no edge. Drift and costs are in the baseline.
  3. Tuning is allowed, but only through walk-forward: parameters are chosen on
     past data and judged on the next unseen window. The stitched out-of-sample
     trades are the evidence. No multiple-testing correction is needed because
     the evidence is out-of-sample by construction.
  4. The verdict has four outcomes, not pass/fail, so "no evidence yet" is not
     confused with "evidence against".
  5. Strategies are checked for lookahead before anything else.

All thresholds are constants at the top of this file. calibrate.py measures how
often they false-alarm on noise and how often they find a planted edge.
"""
import itertools
import math
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence

import numpy as np

MIN_TRADES = 30        # below this, no verdict is given
P_SUPPORTED = 0.05     # random-entry p-value needed for SUPPORTED
P_CHANCE = 0.25        # above this, "no better than chance"
STABLE_CHUNKS = 3      # trades split into this many time chunks
STABLE_MIN_POSITIVE = 2  # chunks that must be profitable for SUPPORTED
N_SIMS = 2000          # random-entry simulations
N_BOOT = 5000          # bootstrap resamples
DETECT_Z = 2.5         # ~ one-sided 5% test with ~80% power


@dataclass
class Trade:
    entry: int
    exit: int
    direction: int
    gross: float          # log return in the trade direction, before costs
    net: float            # gross minus round-trip cost
    lo: Optional[int] = None   # window the trade was allowed to start in
    hi: Optional[int] = None

    @property
    def hold(self) -> int:
        return self.exit - self.entry


# --------------------------------------------------------------------------
# Trades
# --------------------------------------------------------------------------
def extract_trades(closes: Sequence[float], positions: Sequence[int],
                   cost: float = 0.0) -> List[Trade]:
    """Turn a position series into non-overlapping trades.

    positions[i] is the position held after seeing close[i]; the fill is at
    close[i]. A trade is a run of constant non-zero position. A trade still
    open on the last bar is dropped. cost is the round-trip cost as a fraction
    of price (0.0004 = 4 bps)."""
    n = len(closes)
    if len(positions) != n:
        raise ValueError("positions and closes must be the same length")
    trades: List[Trade] = []
    ent, d = (0, positions[0]) if n and positions[0] != 0 else (None, 0)
    for i in range(1, n):
        if positions[i] != positions[i - 1]:
            if ent is not None and d != 0:
                g = d * math.log(closes[i] / closes[ent])
                trades.append(Trade(ent, i, d, g, g - cost))
            if positions[i] != 0:
                ent, d = i, positions[i]
            else:
                ent, d = None, 0
    return trades


def check_causal(strategy: Callable, params: Dict, closes: Sequence[float],
                 probes=(0.5, 0.75)) -> Optional[int]:
    """Lookahead detector. A causal strategy gives the same positions on a
    truncated series as on the full series. Returns the first bar where they
    differ, or None if the strategy is causal."""
    closes = list(closes)
    full = list(strategy(closes, **params))
    for f in probes:
        k = int(len(closes) * f)
        part = list(strategy(closes[:k], **params))
        for i in range(k):
            if part[i] != full[i]:
                return i
    return None


# --------------------------------------------------------------------------
# Basics
# --------------------------------------------------------------------------
def _tstat(a) -> float:
    a = np.asarray(a, float)
    if len(a) < 2:
        return 0.0
    s = a.std(ddof=1)
    return float(a.mean() / (s / math.sqrt(len(a)))) if s > 0 else 0.0


def basic_metrics(trades: List[Trade]) -> Dict:
    n = len(trades)
    if n == 0:
        return {"n": 0}
    net = np.array([t.net for t in trades])
    hold = np.array([t.hold for t in trades])
    wins, losses = net[net > 0], net[net <= 0]
    avg_win = float(wins.mean()) if len(wins) else 0.0
    avg_loss = float(losses.mean()) if len(losses) else 0.0
    payoff = avg_win / abs(avg_loss) if (avg_win > 0 and avg_loss < 0) else None
    be_wr = 1.0 / (1.0 + payoff) if payoff else None
    gl = -float(losses.sum())
    pf = float(wins.sum()) / gl if gl > 0 else None
    eq = np.exp(np.cumsum(net))
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    max_dd = float((eq / peak - 1.0).min())
    streak = best = 0
    for x in net:
        streak = streak + 1 if x <= 0 else 0
        best = max(best, streak)
    return {
        "n": n,
        "long": int(sum(1 for t in trades if t.direction > 0)),
        "short": int(sum(1 for t in trades if t.direction < 0)),
        "win_rate": len(wins) / n,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "payoff_ratio": payoff,
        "breakeven_win_rate": be_wr,
        "expectancy": float(net.mean()),
        "expectancy_gross": float(np.mean([t.gross for t in trades])),
        "profit_factor": pf,
        "total_net": float(net.sum()),
        "max_drawdown": max_dd,
        "longest_losing_streak": int(best),
        "avg_hold_bars": float(hold.mean()),
        "t_stat": _tstat(net),
    }


# --------------------------------------------------------------------------
# Evidence
# --------------------------------------------------------------------------
def bootstrap_ci(nets, rng, n_boot=N_BOOT, level=0.95):
    a = np.asarray(nets, float)
    n = len(a)
    means, done = [], 0
    chunk = max(1, 4_000_000 // n)
    while done < n_boot:
        m = min(chunk, n_boot - done)
        means.append(a[rng.integers(0, n, (m, n))].mean(axis=1))
        done += m
    means = np.concatenate(means)
    return (float(np.quantile(means, (1 - level) / 2)),
            float(np.quantile(means, 1 - (1 - level) / 2)))


def stability(trades: List[Trade], k=STABLE_CHUNKS) -> List[float]:
    net = np.array([t.net for t in trades])
    return [float(c.mean()) for c in np.array_split(net, k) if len(c)]


def random_entry_null(closes, trades: List[Trade], cost: float, rng,
                      n_sims=N_SIMS) -> Dict:
    """The coin-flip comparison. Each simulated trade keeps the real trade's
    direction and holding time but starts at a random time inside the window it
    was allowed to start in. Returns the one-sided p-value for mean net return."""
    lp = np.log(np.asarray(closes, float))
    N = len(lp)
    hold = np.array([t.hold for t in trades])
    dirs = np.array([t.direction for t in trades], float)
    lo = np.array([0 if t.lo is None else t.lo for t in trades])
    hi = np.array([N if t.hi is None else min(t.hi, N) for t in trades])
    span = np.maximum(hi - lo - hold, 1)
    real = float(np.mean([t.net for t in trades]))
    n = len(trades)
    sims, done = [], 0
    chunk = max(1, 3_000_000 // n)
    while done < n_sims:
        m = min(chunk, n_sims - done)
        start = lo + np.floor(rng.random((m, n)) * span).astype(int)
        end = np.minimum(start + hold, N - 1)
        sims.append((dirs * (lp[end] - lp[start]) - cost).mean(axis=1))
        done += m
    sims = np.concatenate(sims)
    return {
        "p_value": float((1 + np.sum(sims >= real)) / (n_sims + 1)),
        "real_mean": real,
        "random_mean": float(sims.mean()),
        "random_p95": float(np.quantile(sims, 0.95)),
    }


def direction_shuffle_null(trades: List[Trade], cost: float, rng,
                           n_sims=N_SIMS) -> Optional[Dict]:
    """Same trade windows, but which trades were long and which were short is
    shuffled. Only meaningful when the strategy trades both directions."""
    dirs = np.array([t.direction for t in trades], float)
    if min((dirs > 0).sum(), (dirs < 0).sum()) < 5:
        return None
    move = np.array([t.gross * t.direction for t in trades])
    real = float(np.mean(dirs * move) - cost)
    n = len(trades)
    sims, done = [], 0
    chunk = max(1, 3_000_000 // n)
    while done < n_sims:
        m = min(chunk, n_sims - done)
        perm = rng.permuted(np.tile(dirs, (m, 1)), axis=1)
        sims.append((perm * move).mean(axis=1) - cost)
        done += m
    sims = np.concatenate(sims)
    return {"p_value": float((1 + np.sum(sims >= real)) / (n_sims + 1))}


def min_detectable_edge(nets) -> float:
    """Smallest average edge per trade this many trades could reliably detect."""
    a = np.asarray(nets, float)
    if len(a) < 2:
        return float("nan")
    return float(DETECT_Z * a.std(ddof=1) / math.sqrt(len(a)))


# --------------------------------------------------------------------------
# Verdict
# --------------------------------------------------------------------------
def decide(m: Dict, p_rand: Optional[float], chunks: List[float], mde: float):
    n = m["n"]
    if n < MIN_TRADES:
        return ("TOO FEW TRADES",
                f"{n} closed trades; at least {MIN_TRADES} are needed before any "
                "verdict. This is missing evidence, not evidence against.")
    if m["expectancy"] <= 0:
        return ("NOT PROFITABLE",
                "Average trade is not profitable after costs.")
    if p_rand is not None and p_rand > P_CHANCE:
        return ("NO BETTER THAN CHANCE",
                f"Profitable on paper, but random entries with the same direction "
                f"and holding time do as well (p={p_rand:.2f}).")
    stable = sum(1 for c in chunks if c > 0) >= STABLE_MIN_POSITIVE
    if p_rand is not None and p_rand <= P_SUPPORTED and stable:
        return ("SUPPORTED",
                f"Profitable after costs, beats random entries (p={p_rand:.3f}), "
                "and holds across time. Not a guarantee of future profit.")
    why = []
    if p_rand is not None and p_rand > P_SUPPORTED:
        why.append(f"random-entry p={p_rand:.2f} is above {P_SUPPORTED}")
    if not stable:
        why.append("profit is concentrated in one stretch of the data")
    return ("PROMISING, NOT CONFIRMED",
            "Positive, but not yet convincing: " + "; ".join(why) + ".")


def analyze(closes, trades: List[Trade], cost: float, seed: int = 7,
            n_sims: int = N_SIMS, n_boot: int = N_BOOT) -> Dict:
    rng = np.random.default_rng(seed)
    m = basic_metrics(trades)
    out: Dict = {"metrics": m, "cost": cost}
    if m["n"] < 2:
        out["verdict"], out["explanation"] = decide(m, None, [], float("nan"))
        return out
    nets = [t.net for t in trades]
    out["min_detectable_edge"] = min_detectable_edge(nets)
    if m["n"] >= MIN_TRADES:
        out["bootstrap_ci_expectancy"] = bootstrap_ci(nets, rng, n_boot)
        out["time_chunks"] = stability(trades)
        out["random_entry"] = random_entry_null(closes, trades, cost, rng, n_sims)
        out["direction_shuffle"] = direction_shuffle_null(trades, cost, rng, n_sims)
    p = out.get("random_entry", {}).get("p_value")
    out["verdict"], out["explanation"] = decide(
        m, p, out.get("time_chunks", []), out["min_detectable_edge"])
    return out


# --------------------------------------------------------------------------
# Entry points
# --------------------------------------------------------------------------
def run_fixed(closes, positions, cost: float = 0.0, **kw) -> Dict:
    """Judge a rule set that was NOT tuned on this data."""
    res = analyze(closes, extract_trades(closes, positions, cost), cost, **kw)
    res["mode"] = "fixed"
    return res


def run_fixed_strategy(closes, strategy, params, cost=0.0, **kw) -> Dict:
    bad = check_causal(strategy, params, closes)
    if bad is not None:
        raise ValueError(f"lookahead detected: positions change with future data "
                         f"(first mismatch at bar {bad})")
    return run_fixed(closes, strategy(list(closes), **params), cost, **kw)


def make_grid(**lists) -> List[Dict]:
    keys = list(lists)
    return [dict(zip(keys, v)) for v in itertools.product(*(lists[k] for k in keys))]


def run_tuned(closes, strategy: Callable, grid: List[Dict], cost: float = 0.0,
              n_folds: int = 4, first_frac: float = 0.4,
              min_tune_trades: int = 15, seed: int = 7, **kw) -> Dict:
    """Walk-forward. For each fold, pick the grid point with the best t-stat on
    all data before the fold, then trade it on the fold. The stitched fold
    trades are judged. Data after a fold never influences that fold."""
    closes = list(closes)
    N = len(closes)
    for params in grid:
        bad = check_causal(strategy, params, closes)
        if bad is not None:
            raise ValueError(f"lookahead detected in {params} (bar {bad})")
    start = int(N * first_frac)
    bounds = [start + int(round(k * (N - start) / n_folds)) for k in range(n_folds + 1)]
    folds, oos = [], []
    for k in range(n_folds):
        lo, hi = bounds[k], bounds[k + 1]
        best, best_t = None, -1e18
        past = closes[:lo]
        for params in grid:
            tr = extract_trades(past, strategy(past, **params), cost)
            if len(tr) < min_tune_trades:
                continue
            t = _tstat([x.net for x in tr])
            if t > best_t:
                best, best_t = params, t
        info = {"window": (lo, hi), "params": best, "tune_t": best_t if best else None}
        if best is not None:
            seg = closes[:hi]
            tr = [x for x in extract_trades(seg, strategy(seg, **best), cost)
                  if x.entry >= lo]
            for x in tr:
                x.lo, x.hi = lo, hi
            oos.extend(tr)
            info["oos_trades"] = len(tr)
            info["oos_expectancy"] = float(np.mean([x.net for x in tr])) if tr else None
        folds.append(info)
    res = analyze(closes, oos, cost, seed=seed, **kw)
    res["mode"] = "tuned"
    res["folds"] = folds
    # optimistic reference: best grid point chosen on ALL data
    ref, ref_t = None, -1e18
    for params in grid:
        tr = extract_trades(closes, strategy(closes, **params), cost)
        if len(tr) >= min_tune_trades:
            t = _tstat([x.net for x in tr])
            if t > ref_t:
                ref, ref_t = (params, float(np.mean([x.net for x in tr]))), t
    res["in_sample_best"] = ref
    res["grid_size"] = len(grid)
    return res


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------
def _pct(x, d=3):
    return "n/a" if x is None else f"{100 * x:.{d}f}%"


def _num(x, d=2):
    return "n/a" if x is None else f"{x:.{d}f}"


def format_report(title: str, r: Dict) -> str:
    m = r["metrics"]
    L = ["=" * 72, title, "=" * 72]
    L.append(f"VERDICT: {r['verdict']}")
    L.append(f"  {r['explanation']}")
    if r.get("mode") == "fixed":
        L.append("  (fixed-rule mode: valid only if these rules were not tuned on this data)")
    if m["n"] == 0:
        return "\n".join(L)
    L += ["", "Basics (per trade, 1x notional, after costs)"]
    L.append(f"  trades {m['n']} (long {m['long']}, short {m['short']}), "
             f"avg hold {m['avg_hold_bars']:.1f} bars")
    L.append(f"  win rate {_pct(m['win_rate'], 1)}  |  break-even win rate "
             f"{_pct(m['breakeven_win_rate'], 1)}  |  payoff "
             f"{_num(m['payoff_ratio'])}")
    L.append(f"  avg win {_pct(m['avg_win'])}  avg loss {_pct(m['avg_loss'])}")
    L.append(f"  expectancy {_pct(m['expectancy'], 4)} per trade "
             f"(gross {_pct(m['expectancy_gross'], 4)}, cost {_pct(r['cost'], 4)})")
    L.append(f"  profit factor {_num(m['profit_factor'])}  |  "
             f"total {_pct(m['total_net'], 2)}  |  max drawdown {_pct(m['max_drawdown'], 2)}"
             f"  |  longest losing streak {m['longest_losing_streak']}")
    if "random_entry" in r:
        re_, ci = r["random_entry"], r["bootstrap_ci_expectancy"]
        L += ["", "Evidence"]
        L.append(f"  coin-flip comparison (random entries, same direction and hold): "
                 f"strategy {_pct(re_['real_mean'], 4)} vs random "
                 f"{_pct(re_['random_mean'], 4)} (95th pct {_pct(re_['random_p95'], 4)}), "
                 f"p={re_['p_value']:.3f}")
        ds = r.get("direction_shuffle")
        if ds:
            L.append(f"  direction shuffle (same windows, long/short labels shuffled): "
                     f"p={ds['p_value']:.3f}")
        L.append(f"  95% interval on expectancy: [{_pct(ci[0], 4)}, {_pct(ci[1], 4)}]")
        L.append("  profit by time third: " +
                 ", ".join(_pct(c, 4) for c in r["time_chunks"]))
    if "min_detectable_edge" in r:
        L.append(f"  with {m['n']} trades, only an average edge of at least "
                 f"{_pct(r['min_detectable_edge'], 4)} per trade could be reliably detected")
    if r.get("mode") == "tuned":
        L += ["", f"Walk-forward ({len(r['folds'])} folds, grid of {r['grid_size']}); "
                  "evidence above is out-of-sample only"]
        for i, f in enumerate(r["folds"]):
            exp = f.get("oos_expectancy")
            L.append(f"  fold {i + 1}: bars {f['window'][0]}-{f['window'][1]}  "
                     f"params {f['params']}  oos trades {f.get('oos_trades', 0)}  "
                     f"oos expectancy {_pct(exp, 4)}")
        if r.get("in_sample_best"):
            p, e = r["in_sample_best"]
            L.append(f"  for reference, best grid point picked on ALL data: {p} at "
                     f"{_pct(e, 4)} per trade (optimistic, selection bias included)")
    return "\n".join(L)

"""Trade-order shuffle: how bad can the drawdown get with the SAME trades in a different order?

A backtest shows one ordering of your trades. A strategy that wins small almost every time and loses big
rarely can look smooth in one ordering and still wipe the account in another. This takes the per-trade returns,
reshuffles them thousands of times (optionally in blocks, to keep losing streaks together), applies your
leverage, and reports what share of shuffled histories hit a drawdown that ends the account.

Input: one number per line, the net return of each trade in basis points of the traded value
(100 bps = 1% move after spread). Leverage = traded value divided by your equity.

    python3 research/analysis_checker/risk_sim.py trades_bps.txt --leverage 1,5,10,20,50 --ruin 0.5

The result is about the past trades you give it. It cannot see a loss bigger than the worst one in the list,
and real spikes can gap through stops, so treat every figure as a best case.
"""
import argparse
import sys
from typing import Dict, List, Sequence

import numpy as np


def kelly_leverage(net: np.ndarray) -> float:
    """Growth-optimal leverage, mean / variance of the per-trade return. Zero when there is no positive average."""
    net = np.asarray(net, float)
    if len(net) < 2:
        return 0.0
    var = float(net.var())
    mean = float(net.mean())
    return mean / var if mean > 0 and var > 0 else 0.0


def shuffle_paths(net: np.ndarray, trades: int, sims: int, block: int, rng) -> np.ndarray:
    """sims x trades matrix of resampled returns. block=1 is a plain shuffle with replacement; larger blocks keep streaks."""
    n = len(net)
    block = max(1, min(block, n))
    nblocks = -(-trades // block)
    starts = rng.integers(0, n, size=(sims, nblocks))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]) % n
    return net[idx.reshape(sims, -1)[:, :trades]]


def simulate(net: Sequence[float], leverage: float, trades: int = 500, sims: int = 2000, ruin_dd: float = 0.5,
             block: int = 1, seed: int = 11) -> Dict[str, float]:
    """Resamples the trade order and compounds equity at `leverage`. Ruin = a fall of ruin_dd from the peak."""
    net = np.asarray(net, float)
    if len(net) < 2:
        raise ValueError("need at least 2 trades")
    rng = np.random.default_rng(seed)
    paths = shuffle_paths(net, trades, sims, block, rng)
    growth = np.maximum(1.0 + leverage * paths, 0.0)         # a loss of more than the whole equity leaves zero, not negative
    equity = np.cumprod(growth, axis=1)
    peak = np.maximum.accumulate(np.concatenate([np.ones((sims, 1)), equity], axis=1), axis=1)[:, 1:]
    dd = 1.0 - equity / peak
    maxdd = dd.max(axis=1)
    return {"leverage": float(leverage), "trades": trades,
            "median_final": float(np.median(equity[:, -1])), "mean_final": float(equity[:, -1].mean()),
            "p_below_start": float((equity[:, -1] < 1.0).mean()),
            "dd50": float(np.median(maxdd)), "dd95": float(np.quantile(maxdd, 0.95)), "dd99": float(np.quantile(maxdd, 0.99)),
            "p_ruin": float((maxdd >= ruin_dd).mean()), "ruin_dd": ruin_dd,
            "p_wipeout": float((equity.min(axis=1) <= 0.0).mean())}


def worst_in_order(net: np.ndarray, leverage: float) -> float:
    """Drawdown of the trades exactly as they happened, for comparison with the shuffled worst cases."""
    eq = np.cumprod(np.maximum(1.0 + leverage * np.asarray(net, float), 0.0))
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    return float((1.0 - eq / peak).max())


def report(net: Sequence[float], leverages: Sequence[float] = (1, 5, 10, 20, 50), trades: int = 500, sims: int = 2000,
           ruin_dd: float = 0.5, block: int = 1, label: str = "") -> str:
    net = np.asarray(net, float)
    k = kelly_leverage(net)
    lines = [f"TRADE-ORDER SHUFFLE{('  ' + label) if label else ''}",
             f"{len(net)} trades, average {net.mean() * 1e4:+.2f} bps, worst {net.min() * 1e4:+.1f} bps, "
             f"win {(net > 0).mean() * 100:.0f}%.  {sims} shuffles of {trades} trades"
             + (f", in blocks of {block}" if block > 1 else "") + ".",
             f"ruin = a fall of {ruin_dd * 100:.0f}% from the equity peak", ""]
    if k <= 0:
        lines.append("Growth-optimal leverage: ZERO. The average trade is not positive, so every leverage loses in the long run.")
    else:
        lines.append(f"Growth-optimal (Kelly) leverage: {k:.1f}x. Half of that is the usual ceiling. Above {2 * k:.1f}x the median "
                     f"outcome shrinks even though the average still looks large.")
    lines += ["", "leverage  median end  ends below start  typical worst drawdown  bad-luck drawdown (95%)  chance of ruin  as happened"]
    for lev in leverages:
        r = simulate(net, lev, trades, sims, ruin_dd, block)
        lines.append(f"{lev:>6.0f}x  {r['median_final']:>9.2f}x  {r['p_below_start'] * 100:>14.0f}%  {r['dd50'] * 100:>20.0f}%  "
                     f"{r['dd95'] * 100:>21.0f}%  {r['p_ruin'] * 100:>12.1f}%  {worst_in_order(net, lev) * 100:>9.0f}%")
    lines += ["", "median end = account value after the trades, as a multiple of the start. 'as happened' is the drawdown of the",
              "trades in their real order. If the bad-luck column is far worse than that one, the real order was lucky.",
              "Only losses as large as the worst trade in the list can appear here. A bigger spike will do worse."]
    return "\n".join(lines)


def load_bps(path: str) -> np.ndarray:
    vals: List[float] = []
    with open(path) as f:
        for ln in f:
            ln = ln.strip().replace(",", " ").split()
            if not ln:
                continue
            try:
                vals.append(float(ln[-1]))
            except ValueError:
                continue                      # header or text line
    if len(vals) < 20:
        raise ValueError("need at least 20 trade returns, one per line, in basis points")
    return np.array(vals) / 1e4


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--leverage", default="1,5,10,20,50")
    ap.add_argument("--trades", type=int, default=500)
    ap.add_argument("--sims", type=int, default=2000)
    ap.add_argument("--ruin", type=float, default=0.5, help="drawdown from peak that counts as ruin, 0.5 = lose half")
    ap.add_argument("--block", type=int, default=1, help="block length; 5 to 10 keeps losing streaks together")
    a = ap.parse_args(argv)
    net = load_bps(a.file)
    print(report(net, [float(x) for x in a.leverage.split(",")], a.trades, a.sims, a.ruin, a.block))


if __name__ == "__main__":
    main()

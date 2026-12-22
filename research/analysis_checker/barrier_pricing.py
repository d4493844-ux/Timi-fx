#!/usr/bin/env python3
"""
Does Deriv price its touch contracts as if the barrier were watched continuously?

A touch contract on a synthetic index can only be touched AT A TICK: between ticks the price does not
exist. The textbook closed-form touch price assumes the barrier is watched continuously, which counts paths
that dip past the barrier and come back between observations. At short durations that difference is large.

Verified here by simulation against Broadie, Glasserman and Kou's 0.5826 barrier shift:

    ticks  barrier (tick sd)   continuous   true discrete   gap in points of payout
        5                0.5       0.8231          0.6237                      19.9
        5                1.0       0.6547          0.4875                      16.7
       10                1.0       0.7518          0.6196                      13.2

If Deriv prices with the continuous formula, the NO-TOUCH side is underpriced by those amounts, which is
far more than any plausible markup. One scan of its own quotes answers it.

THE PRIOR IS AGAINST FINDING ANYTHING, AND SHOULD BE SAID OUT LOUD
    These are Deriv's own invented products. The price is generated tick by tick and exists nowhere else,
    so the discrete model is not a correction to reality here - it IS the process. A desk pricing a product
    it generates itself has every reason to price the lattice it built. The published evidence that they use
    a continuous formula is one old open-source library that may not resemble the live engine.
    So expect no edge. The scan is worth running because it is cheap and because nobody has published the
    answer, not because the answer is likely to be yes.

FAIR VALUE COMES FROM THE REAL TICKS, NOT FROM A GAUSSIAN
    Resampling the symbol's own tick returns keeps whatever fat tails it has. A Gaussian assumption would
    put the error in our own fair value rather than in Deriv's price, which is the wrong way round.

    python3 research/analysis_checker/barrier_pricing.py --symbol R_100
    python3 research/analysis_checker/barrier_pricing.py --symbol 1HZ100V --ticks 5,7,10 --sims 400000
"""
import argparse
import math
import os
import sys
from typing import Dict, List, Optional, Sequence

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BGK = 0.5826            # Broadie, Glasserman and Kou's shift, in one monitoring interval's sd
DEFAULT_TICKS = (5, 7, 10)
DEFAULT_SD = (0.5, 1.0, 1.5, 2.0, 2.5, 3.0)


def norm_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def tick_returns(prices: Sequence[float]) -> np.ndarray:
    p = np.asarray(prices, float)
    p = p[np.isfinite(p) & (p > 0)]
    if len(p) < 1000:
        raise ValueError(f"only {len(p)} usable ticks; fetch more pages")
    r = np.diff(np.log(p))
    return r[np.isfinite(r)]


def continuous_touch(n: int, k_sd: float) -> float:
    """Textbook one-touch on a driftless walk, barrier k_sd tick-standard-deviations away."""
    return min(1.0, 2.0 * norm_cdf(-k_sd / math.sqrt(n)))


def bgk_touch(n: int, k_sd: float) -> float:
    """The same formula with the barrier pushed out by 0.5826 of one tick's sd."""
    return min(1.0, 2.0 * norm_cdf(-(k_sd + BGK) / math.sqrt(n)))


def discrete_touch(returns: np.ndarray, n: int, k_sds: Sequence[float], sims: int = 200000,
                   seed: int = 5, include_entry: bool = False) -> Dict[float, float]:
    """Resample the symbol's own ticks. One path set serves every barrier, read off the running extreme.

    `include_entry` decides whether a touch is possible at the entry tick itself. The convention moves the
    answer by several points, so it is reported both ways rather than assumed."""
    rng = np.random.default_rng(seed)
    sd = float(returns.std(ddof=1))
    if sd <= 0:
        raise ValueError("ticks have no variation")
    draws = rng.choice(returns, size=(sims, n), replace=True)
    path = np.cumsum(draws, axis=1)
    if include_entry:
        path = np.concatenate([np.zeros((sims, 1)), path], axis=1)
    lo = path.min(axis=1)
    hi = path.max(axis=1)
    out = {}
    for k in k_sds:
        b = k * sd
        out[k] = float(np.mean((lo <= -b) | (hi >= b)))      # either side: a double-barrier touch
    return out


def path_maxima(returns: np.ndarray, n: int, sims: int = 200000, seed: int = 5) -> np.ndarray:
    """The running maximum of each simulated path, in log units. One set prices every barrier."""
    rng = np.random.default_rng(seed)
    return np.cumsum(rng.choice(returns, size=(sims, n), replace=True), axis=1).max(axis=1)


def touch_at(hi: np.ndarray, k_sd: float, sd: float) -> float:
    """P(touch) at an arbitrary barrier, read off a path set already simulated."""
    return float(np.mean(hi >= k_sd * sd))


def one_sided_discrete(returns: np.ndarray, n: int, k_sds: Sequence[float], sims: int = 200000,
                       seed: int = 5) -> Dict[float, float]:
    """A single upper barrier, which is what Deriv's one-touch actually is."""
    sd = float(returns.std(ddof=1))
    hi = path_maxima(returns, n, sims, seed)
    return {k: touch_at(hi, k, sd) for k in k_sds}


def implied_prob(ask: float, payout: float = 1.0) -> float:
    """With a payout of 1, the ask IS the implied probability, markup included."""
    return float(ask) / float(payout) if payout else float("nan")


def bonferroni_z(cells: int, alpha: float = 0.05) -> float:
    """One-sided z a single cell must clear for a family-wide error of alpha."""
    from statistics import NormalDist
    return NormalDist().inv_cdf(1.0 - alpha / max(1, cells))


def cell_edge(fair_touch: float, ask: float, sims: int, side: str = "NOTOUCH") -> Dict:
    """Edge in points of payout for the side actually quoted.

    The whole claim is that the NO-TOUCH side is underpriced, and a no-touch pays when the touch does NOT
    happen, so its fair value is 1 - P(touch). Measuring the one-touch edge instead returns the same number
    with the sign flipped, which reads as a large loss precisely when the finding is real."""
    fair = (1.0 - fair_touch) if side.upper() == "NOTOUCH" else fair_touch
    edge = fair - ask
    se = math.sqrt(max(fair * (1 - fair), 1e-12) / sims)
    return {"fair": fair, "fair_touch": fair_touch, "side": side.upper(), "ask": ask, "edge": edge,
            "se": se, "z": edge / se if se > 0 else 0.0}


def format_scan(symbol: str, rows: List[Dict], sd_bps: float, cells: int, alpha: float = 0.05) -> str:
    zbar = bonferroni_z(cells, alpha)
    L = [f"TOUCH PRICING   {symbol}   one tick's sd = {sd_bps:.4f} bps",
         f"{cells} cells in this family, so a single cell needs z > {zbar:.2f} at {alpha * 100:.0f}% "
         f"family error.", "",
         f"quoted side: {rows[0].get('side', 'NOTOUCH') if rows else 'NOTOUCH'}. "
         f"Columns are touch probabilities; the ask and the edge are on the quoted side.", "",
         "ticks  barrier   continuous   discrete   Deriv ask   edge(pts)      z",
         "(barrier is what Deriv actually priced, after its two-decimal rounding)"]
    quoted = [r for r in rows if r.get("ask") is not None]
    for r in rows:
        if r.get("ask") is None:
            L.append(f"{r['n']:>5}  {r.get('k_used', r['k']):>6.2f}   {r['cont']:>10.4f}   "
                     f"{r['disc']:>8.4f}   {'refused':>9}   {'-':>9}   {'-':>6}   "
                     f"{r.get('why', '')[:44]}")
            continue
        L.append(f"{r['n']:>5}  {r.get('k_used', r['k']):>6.2f}   {r['cont']:>10.4f}   "
                 f"{r['disc']:>8.4f}   {r['ask']:>9.4f}   {r['edge'] * 100:>+9.2f}   {r['z']:>+6.2f}")
    L.append("")
    if not quoted:
        whys = [r.get("why", "") for r in rows if r.get("ask") is None]
        near = [r for r in rows if "at least" in r.get("why", "") and "pip" in r.get("why", "")]
        L += ["Deriv quoted nothing in this grid, so its pricing was not tested."]
        if any("decimal" in w for w in whys):
            L += ["Some cells were refused on barrier FORMAT (more than two decimals), which is a bug in the",
                  "request, not an answer from Deriv. Those cells have not been tested either."]
        if near:
            widest = max(r.get("k_used", r["k"]) for r in near)
            L += [f"At least one cell was refused for being too close to the spot, the widest at "
                  f"{widest:.2f} tick sd.",
                  "Deriv enforces a minimum barrier distance, and it bites hardest exactly where the",
                  "discrete-monitoring gap is largest. Re-run with --sd starting above that."]
        L += ["Check which durations and barriers it offers with: contract_scan.py offers"]
        return "\n".join(L)
    winners = [r for r in quoted if r["z"] > zbar]
    def on_side(r, p):
        return (1.0 - p) if r.get("side", "NOTOUCH") == "NOTOUCH" else p
    near_cont = sum(1 for r in quoted
                    if abs(r["ask"] - on_side(r, r["cont"])) < abs(r["ask"] - on_side(r, r["disc"])))
    L += [f"Deriv's ask sat closer to the CONTINUOUS price in {near_cont} of {len(quoted)} quoted cells, "
          f"and closer to the",
          f"discrete price in {len(quoted) - near_cont}."]
    if near_cont > len(quoted) * 0.7:
        L += ["That pattern is what a continuous pricing model looks like. It is the thing worth finding."]
    else:
        L += ["Deriv prices the lattice it built, which is what a desk pricing its own product should do.",
              "The discrete-monitoring gap is real arithmetic; it is not Deriv's mistake to collect."]
    if winners:
        best = max(winners, key=lambda r: r["z"])
        L += ["", f"{len(winners)} cell(s) clear the family bar. Best: {best['n']} ticks at {best['k']:.1f} "
                  f"sd, edge {best['edge'] * 100:+.2f} points, z {best['z']:+.2f}.",
              "Before any money: re-run on a different stretch of ticks, then place a handful of contracts at",
              "the minimum stake and compare realised payout with fair value. Note also that Deriv's terms let",
              "it reverse trades it judges a manifest pricing error, so a confirmed mispricing is not",
              "necessarily a collectable one."]
    else:
        L += ["", "No cell clears the family bar. Nothing to trade here."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", default="R_100")
    ap.add_argument("--pages", type=int, default=20)
    ap.add_argument("--ticks", default="5,7,10")
    ap.add_argument("--sd", default="0.5,1.0,1.5,2.0,2.5,3.0", help="barriers in tick standard deviations")
    ap.add_argument("--sims", type=int, default=200000)
    ap.add_argument("--side", default="NOTOUCH", help="NOTOUCH is the side the claim says is underpriced")
    ap.add_argument("--no-quotes", action="store_true", help="fair values only, no API calls")
    ap.add_argument("--verbose", action="store_true", help="print every gateway attempt")
    a = ap.parse_args(argv)
    from analysis_checker import contract_scan as cs, tick_scalp as ts, trials

    print(f"{a.symbol}: loading {a.pages} pages of ticks ...", flush=True)
    prices = ts.load_ticks(a.symbol, a.pages)["p"]
    r = tick_returns(prices)
    sd_bps = float(r.std(ddof=1)) * 1e4
    ns = [int(x) for x in a.ticks.split(",")]
    ks = [float(x) for x in a.sd.split(",")]
    print(f"{len(r)} ticks, one tick's sd = {sd_bps:.4f} bps. Simulating {a.sims} paths per duration ...",
          flush=True)

    spot = None if a.no_quotes else cs.spot_price(a.symbol, verbose=a.verbose)
    sd = float(r.std(ddof=1))
    rows, seen = [], set()
    for n in ns:
        hi = path_maxima(r, n, a.sims)
        for k in ks:
            row = {"n": n, "k": k, "cont": continuous_touch(n, k), "bgk": bgk_touch(n, k),
                   "disc": touch_at(hi, k, sd), "ask": None}
            if not a.no_quotes:
                q = cs.quote_barrier(a.symbol, n, k * sd_bps, spot, a.side, verbose=a.verbose)
                # Deriv rounds the barrier to two decimals, so fair value is recomputed at the barrier it
                # actually priced, not at the one asked for.
                k_used = q["barrier_bps_used"] / sd_bps if sd_bps else k
                row["k_used"] = k_used
                row["disc"] = touch_at(hi, k_used, sd)
                row["cont"], row["bgk"] = continuous_touch(n, k_used), bgk_touch(n, k_used)
                if q["quoted"]:
                    row.update(cell_edge(row["disc"], implied_prob(q["ask"], q.get("payout", 1.0)),
                                         a.sims, a.side))
                else:
                    row["why"] = q.get("why", "")
                    short = row["why"][:60]
                    if short not in seen:
                        seen.add(short)
                        print(f"  refused ({n}t, {k} sd): {short}", flush=True)
            rows.append(row)
    trials.record(f"touch pricing {a.symbol}", len(rows))
    print()
    print(format_scan(a.symbol, rows, sd_bps, len(rows)))
    print()
    print(trials.line())


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Does TIMI's signal still predict anything after entry, and for how long?

This is the measurement every dynamic exit depends on. A stop or target that moves with
"how good the signal still looks" needs to know what the signal was worth in the first
place, and for how many bars. Without that number the moving exit is just a different
arbitrary rule, and on a driftless instrument it cannot be anything else: Doob's optional
stopping theorem fixes the average outcome of EVERY exit rule, so an exit changes the
shape of the loss distribution and never its mean. Measuring drift first is what separates
"this exit captures decay" from "this exit holds for a shorter time".

Three readings, all on past signals and 1-minute candles:

  MARKOUT       the average signed move h bars after entry, in entry ATR. It rises while
                the signal still predicts, flattens at the useful horizon and falls if the
                move reverts. A markout that is negative from bar 1 means the signal is
                late, not decaying.

  EDGE RATIO    mean favourable excursion over mean adverse excursion, by bar. Where it
                stops rising, waiting buys as much adverse movement as favourable.

  INCREMENTAL   the correlation between the signal's own score and the return in bar h
  IC            alone. A score whose IC is zero at every horizon has nothing to decay,
                and no exit built on it can work.

WHAT HONEST OUTPUT LOOKS LIKE. On R_50, R_100 or a Step index the markout must sit at
zero at every horizon and the edge ratio at 1.00. Those are the controls. A positive
markout there is a bug - almost always entry priced at the signal bar's close instead of
the next bar's open - and finding one invalidates every other row in the table.

Overlapping signals make neighbouring horizons correlated, so the bands come from a block
bootstrap over signals in time order rather than from a standard error that assumes
independence.

    python3 research/analysis_checker/decay_profile.py --signals mt5_signals.csv \\
        --symbol BOOM500 --mt5-name "Boom 500 Index" --horizon 60
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Dict, List, Optional, Sequence

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import plan  # noqa: E402

BLOCK = 5            # signals per bootstrap block, matching risk_sim.py
BOOTSTRAPS = 1000


def _score_of(sig: Dict) -> Optional[float]:
    for k in ("confidence", "score", "conf"):
        if k in sig and sig[k] is not None:
            try:
                return float(sig[k])
            except (TypeError, ValueError):
                return None
    return None


def paths(d: Dict, sigs: List[Dict], horizon: int) -> Dict:
    """Per-signal forward paths, in units of entry ATR.

    Entry is the OPEN OF THE BAR AFTER the signal bar. Never the signal bar's own close:
    that close is what produced the signal, so using it as the fill prices a trade at
    information it did not have, and every number downstream becomes fiction.
    """
    ep = np.asarray(d["epoch"], dtype=float)
    o, h, l, c = (np.asarray(d[k], dtype=float) for k in ("open", "high", "low", "close"))
    atr_all = plan.seasonal_atr(ep, h, l, c)

    mk = np.full((len(sigs), horizon), np.nan)     # signed move, in ATR
    mfe = np.full((len(sigs), horizon), np.nan)    # best excursion so far, in ATR
    mae = np.full((len(sigs), horizon), np.nan)    # worst excursion so far, in ATR
    sides, scores, used = [], [], []

    for n, s in enumerate(sigs):
        i = int(np.searchsorted(ep, s["epoch"], side="right")) - 1
        e = i + 1
        if i < 0 or ep[0] > s["epoch"] or e + horizon >= len(ep):
            continue
        atr = atr_all[i]
        if not (atr > 0):
            continue
        side = float(s["side"])
        entry = o[e]
        fav = adv = 0.0
        for k in range(horizon):
            j = e + k
            mk[n, k] = side * (c[j] - entry) / atr
            fav = max(fav, side * (h[j] - entry) if side > 0 else side * (l[j] - entry))
            adv = max(adv, side * (entry - l[j]) if side > 0 else side * (entry - h[j]))
            mfe[n, k] = fav / atr
            mae[n, k] = adv / atr
        sides.append(side)
        scores.append(_score_of(s))
        used.append(n)

    idx = np.array(used, dtype=int)
    return {
        "markout": mk[idx], "mfe": mfe[idx], "mae": mae[idx],
        "side": np.array(sides), "score": scores, "n": len(idx),
        "skipped": len(sigs) - len(idx),
    }


def unconditional(d: Dict, horizon: int) -> np.ndarray:
    """The instrument's OWN average move over each horizon, measured from every bar.

    This is the benchmark, and leaving it out is how a markout measures the asset instead
    of the signal. Signals are rarely balanced between long and short - TIMI's Boom 500
    signals are almost all BUY - and Boom 500 grinds down between spikes and gaps up on
    them. An all-BUY markout on it would report the instrument's shape as signal quality.

    A block bootstrap over signals cannot catch this: every signal sits on the SAME price
    path, so resampling them is conditional on that path's own drift and the band comes out
    far too narrow. Subtracting the unconditional move is what removes it.
    """
    ep = np.asarray(d["epoch"], dtype=float)
    o, h, l, c = (np.asarray(d[k], dtype=float) for k in ("open", "high", "low", "close"))
    atr = plan.seasonal_atr(ep, h, l, c)
    n = len(c)
    out = np.full(horizon, np.nan)
    i = np.arange(1, n - horizon - 1)
    i = i[atr[i - 1] > 0]
    if len(i) < 50:
        return out
    base = o[i] / 1.0
    for k in range(horizon):
        out[k] = float(np.mean((c[i + k] - base) / atr[i - 1]))
    return out


def block_band(x: np.ndarray, n_boot: int = BOOTSTRAPS, block: int = BLOCK,
               seed: int = 7) -> Dict:
    """Bootstrap the column means in blocks, because neighbouring signals overlap."""
    rng = np.random.default_rng(seed)
    n, H = x.shape
    if n < 2 * block:
        return {"mean": np.nanmean(x, axis=0), "lo": np.full(H, np.nan),
                "hi": np.full(H, np.nan), "enough": False}
    nb = max(1, n // block)
    draws = np.empty((n_boot, H))
    for b in range(n_boot):
        starts = rng.integers(0, max(1, n - block), nb)
        rows = np.concatenate([np.arange(s, min(s + block, n)) for s in starts])
        draws[b] = np.nanmean(x[rows], axis=0)
    return {"mean": np.nanmean(x, axis=0),
            "lo": np.nanquantile(draws, 0.025, axis=0),
            "hi": np.nanquantile(draws, 0.975, axis=0), "enough": True}


def placebo(d: Dict, n_sig: int, long_share: float, horizon: int,
            n_draws: int = 500, seed: int = 13) -> np.ndarray:
    """Random entries on the SAME path with the SAME long/short mix.

    This is the band that works. A bootstrap over signals is conditional on the one price
    path they all sit on, so a path that happened to drift up makes every long signal look
    predictive and the bootstrap cannot tell. Random entries inherit that identical drift,
    so comparing like with like cancels it exactly - the same random-entry null the plan
    engine uses, for the same reason.
    """
    ep = np.asarray(d["epoch"], dtype=float)
    o, h, l, c = (np.asarray(d[k], dtype=float) for k in ("open", "high", "low", "close"))
    atr = plan.seasonal_atr(ep, h, l, c)
    n = len(c)
    valid = np.arange(1, n - horizon - 2)
    valid = valid[atr[valid] > 0]
    if len(valid) < 50 or n_sig < 1:
        return np.full((0, horizon), np.nan)
    rng = np.random.default_rng(seed)
    draws = np.empty((n_draws, horizon))
    for b in range(n_draws):
        i = rng.choice(valid, n_sig, replace=True)
        sd = np.where(rng.random(n_sig) < long_share, 1.0, -1.0)
        base, a = o[i + 1], atr[i]
        for k in range(horizon):
            draws[b, k] = float(np.mean(sd * (c[i + 1 + k] - base) / a))
    return draws


def edge_ratio(mfe: np.ndarray, mae: np.ndarray) -> np.ndarray:
    """Favourable over adverse excursion, by bar. 1.00 is the no-edge value."""
    f = np.nanmean(mfe, axis=0)
    a = np.nanmean(mae, axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(a > 0, f / a, np.nan)


def incremental_ic(markout: np.ndarray, scores: Sequence[Optional[float]]) -> Optional[np.ndarray]:
    """Correlation of the signal's score with the return in bar h alone.

    Needs a score that varies. A constant confidence carries no information to correlate,
    which is itself worth knowing.
    """
    s = np.array([np.nan if v is None else v for v in scores], dtype=float)
    ok = np.isfinite(s)
    if ok.sum() < 30 or np.nanstd(s[ok]) == 0:
        return None
    H = markout.shape[1]
    out = np.full(H, np.nan)
    for hh in range(H):
        step = markout[:, hh] - (markout[:, hh - 1] if hh else 0.0)
        m = ok & np.isfinite(step)
        if m.sum() >= 30 and np.std(step[m]) > 0:
            out[hh] = float(np.corrcoef(s[m], step[m])[0, 1])
    return out


def decay_fit(ic: Optional[np.ndarray]) -> Optional[Dict]:
    """Fit IC(h) = IC0 * exp(-h/kappa) over the leading positive stretch."""
    if ic is None:
        return None
    pos = [(h, v) for h, v in enumerate(ic, start=1) if np.isfinite(v) and v > 0]
    if len(pos) < 5:
        return None
    hs = np.array([p[0] for p in pos], dtype=float)
    vs = np.log(np.array([p[1] for p in pos], dtype=float))
    b, a = np.polyfit(hs, vs, 1)
    if b >= -1e-9:          # flat or rising: nothing is decaying
        return {"kappa": float("inf"), "half_life": float("inf"), "ic0": float(np.exp(a))}
    if b >= 0:
        return {"kappa": float("inf"), "half_life": float("inf"), "ic0": float(np.exp(a))}
    kappa = -1.0 / b
    return {"kappa": float(kappa), "half_life": float(kappa * np.log(2)),
            "ic0": float(np.exp(a))}


def analyse(d: Dict, sigs: List[Dict], horizon: int = 60, n_boot: int = BOOTSTRAPS,
            benchmark: bool = True, cost_bps: float = 0.0) -> Dict:
    p = paths(d, sigs, horizon)
    if p["n"] == 0:
        return {"n": 0, "skipped": p["skipped"]}

    # Excess over the instrument's own move, so the number measures selection and not the
    # asset. Each signal's benchmark carries its own sign: a short earns the negative of it.
    bench = unconditional(d, horizon) if benchmark else np.zeros(horizon)
    raw = p["markout"]
    excess = raw - np.outer(p["side"], np.nan_to_num(bench))
    mk = block_band(excess, n_boot)
    longs = float(np.mean(p["side"] > 0))
    pl = placebo(d, p["n"], longs, horizon, min(500, n_boot))
    er = edge_ratio(p["mfe"], p["mae"])
    ic = incremental_ic(excess, p["score"])
    finite = np.isfinite(mk["mean"])
    peak = int(np.nanargmax(mk["mean"])) + 1 if finite.any() else None
    e_peak = int(np.nanargmax(er)) + 1 if np.isfinite(er).any() else None
    ep = np.asarray(d["epoch"], dtype=float)
    atr_med = float(np.median(plan.seasonal_atr(
        ep, np.asarray(d["high"], float), np.asarray(d["low"], float),
        np.asarray(d["close"], float))))
    px = float(np.median(np.asarray(d["close"], float)))
    cost_atr = (px * cost_bps / 1e4) / atr_med if (cost_bps > 0 and atr_med > 0) else None
    from datetime import datetime, timezone
    iso = lambda e: datetime.fromtimestamp(e, tz=timezone.utc).strftime("%Y-%m-%d")
    return {
        "n": p["n"], "skipped": p["skipped"], "horizon": horizon,
        "cost_atr": cost_atr,
        "candles": {"bars": len(ep), "first": iso(ep[0]), "last": iso(ep[-1]),
                    "days": (ep[-1] - ep[0]) / 86400.0},
        "long_share": longs, "benchmark": bench,
        "raw_mean": np.nanmean(raw, axis=0),
        "markout": mk, "edge_ratio": er, "ic": ic, "decay": decay_fit(ic),
        "placebo_mean": np.nanmean(pl, axis=0) if len(pl) else None,
        "placebo_p95": np.nanquantile(pl, 0.95, axis=0) if len(pl) else None,
        # The peak bar is chosen by looking at the data, so it must be judged against the
        # distribution of the MAXIMUM a random set reaches across the same horizons. Testing
        # the chosen peak against a per-horizon threshold is selection bias, and it let a
        # driftless path pass at one seed in three.
        "placebo_max_p95": float(np.nanquantile(np.nanmax(pl, axis=1), 0.95))
        if len(pl) else None,
        # The other tail. A setup can fail by being WORSE than random, which is a finding
        # in its own right and the first version of this file could not see it at all:
        # it compared the floor against a positive edge only.
        "placebo_min_p05": float(np.nanquantile(np.nanmin(pl, axis=1), 0.05))
        if len(pl) else None,
        "placebo_sd": np.nanstd(pl, axis=0, ddof=1) if len(pl) else None,
        "n_negative": int(np.sum(np.nanmean(excess, axis=0) < 0)),
        "peak_bar": peak,
        "peak_value": float(mk["mean"][peak - 1]) if peak else None,
        "peak_lo": float(mk["lo"][peak - 1]) if peak and mk["enough"] else None,
        "e_peak_bar": e_peak,
        "mae_p90_all": float(np.nanquantile(p["mae"][:, -1], 0.90)),
    }


def verdict(r: Dict, control: bool) -> str:
    if r.get("n", 0) == 0:
        return "No signals fell inside the candle history. Nothing measured."
    pk = r["peak_value"]
    # Significance comes from the placebo. The bootstrap band is for display only: it is
    # conditional on this path and cannot see the path's own drift.
    lo = None
    if r.get("placebo_max_p95") is not None and r.get("peak_bar"):
        raw_pk = float(r["raw_mean"][r["peak_bar"] - 1])
        p95 = float(r["placebo_max_p95"])
        r["placebo_beat"] = raw_pk > p95
        lo = raw_pk - p95
        pk = raw_pk
    if control:
        flat = lo is None or lo <= 0
        return ("CONTROL OK: markout is flat at zero as a driftless index must be."
                if flat else
                f"CONTROL FAILED: markout peaks at {pk:+.3f} ATR with a lower bound of "
                f"{lo:+.3f}, which cannot happen on a driftless index. Suspect the entry "
                f"fill is priced at the signal bar's close. Treat every other row as void.")
    if lo is None:
        return (f"Peak markout {pk:+.3f} ATR at bar {r['peak_bar']}, but too few signals "
                f"for a band. This is missing evidence, not a negative result.")
    # A floor wider than the thing being measured is missing evidence, not a null.
    # Saying "no drift" when the sample could not have seen drift four times the size of
    # the spread is the data-ceiling mistake this whole project exists to avoid.
    floor = r.get("placebo_max_p95")
    cost_atr = r.get("cost_atr")

    # Check the losing side FIRST. A sample too small to confirm an edge can still be
    # large enough to show the setup is worse than random, and that is actionable: it
    # says the entry is pointing the wrong way, not that the question is open.
    worst = r.get("placebo_min_p05")
    sd = r.get("placebo_sd")
    H = r.get("horizon", 0)
    if worst is not None and sd is not None and H:
        mean_ex = r["markout"]["mean"]
        end = int(np.nanargmin(mean_ex)) if np.any(np.isfinite(mean_ex)) else None
        if end is not None and np.isfinite(sd[end]) and sd[end] > 0:
            z = float(mean_ex[end] / sd[end])
            neg = r.get("n_negative", 0)
            if mean_ex[end] < worst and neg >= 0.8 * H:
                r["worse_than_random"] = True
                return (f"WORSE THAN RANDOM. The markout is negative at {neg} of {H} "
                        f"horizons and reaches {mean_ex[end]:+.3f} ATR at bar {end+1}, "
                        f"{abs(z):.1f} standard errors below random entries with the same "
                        f"long/short mix. The entry is not merely failing to predict - it "
                        f"is pointing the wrong way, and holding longer makes it worse.")

    if floor is not None and cost_atr and floor > cost_atr:
        return (f"UNDERPOWERED: {r['n']} signals give a floor of {floor:.2f} ATR, but the "
                f"round trip costs only {cost_atr:.2f} ATR. This sample could not see an "
                f"edge {floor/cost_atr:.0f}x larger than the cost, so it says nothing "
                f"either way. Get more signals inside the candle range, or use a coarser "
                f"granularity to reach further back.")
    if lo <= 0:
        return (f"NO MEASURABLE DRIFT after entry. Peak markout {pk:+.3f} ATR at bar "
                f"{r['peak_bar']}, lower bound {lo:+.3f}, against a floor of "
                f"{floor:.2f} ATR. Nothing here for a decay exit to detect.")
    one_sided = ""
    if r.get("long_share") is not None and not 0.25 <= r["long_share"] <= 0.75:
        side = "long" if r["long_share"] > 0.5 else "short"
        one_sided = (f" Note: {100*max(r['long_share'], 1-r['long_share']):.0f}% of these "
                     f"signals are {side}, so this rests heavily on the benchmark "
                     f"subtraction being right.")
    return (f"DRIFT PRESENT: peak markout {pk:+.3f} ATR at bar {r['peak_bar']}, lower "
            f"bound {lo:+.3f}. A time stop near bar {r['peak_bar']} is the first exit to "
            f"try; confirm on signals this profile never saw." + one_sided)


def format_report(r: Dict, label: str, control: bool = False) -> str:
    if r.get("n", 0) == 0:
        return f"\n{label}: {verdict(r, control)}\n"
    L = [f"\n{label}  ·  {r['n']} signals measured, {r['skipped']} outside the candle range"]
    if r.get("candles"):
        c = r["candles"]
        L.append(f"candles: {c['bars']:,} bars, {c['first']} to {c['last']} "
                 f"({c['days']:.0f} days)")
    if r.get("cost_atr"):
        L.append(f"round trip costs {r['cost_atr']:.2f} ATR at the assumed spread")
    L.append("")
    L.append(f"{r['long_share']*100:.0f}% long, {(1-r['long_share'])*100:.0f}% short"
             f"  ·  markout is excess over the instrument's own move\n")
    L.append(f"{'bar':>4} {'raw':>8} {'excess':>9} {'rnd p95':>9} {'E-ratio':>9} {'IC':>8}")
    L.append("-" * 61)
    mk, er, ic = r["markout"], r["edge_ratio"], r["ic"]
    step = max(1, r["horizon"] // 15)
    for h in range(0, r["horizon"], step):
        icv = f"{ic[h]:>8.3f}" if ic is not None and np.isfinite(ic[h]) else f"{'-':>8}"
        p95 = (f"{r['placebo_p95'][h]:>9.3f}" if r.get("placebo_p95") is not None
               else f"{'-':>9}")
        L.append(f"{h+1:>4} {r['raw_mean'][h]:>8.3f} {mk['mean'][h]:>9.3f} "
                 f"{p95} {er[h]:>9.2f} {icv}")
    if r["decay"]:
        dd = r["decay"]
        hl = "never" if dd["half_life"] == float("inf") else f"{dd['half_life']:.1f} bars"
        L.append(f"\nIC decay: IC0 {dd['ic0']:.3f}, half-life {hl}")
    elif r["ic"] is None:
        L.append("\nIC: not computed - the signal score was missing or constant.")
    L += ["", f"Edge ratio peaks at bar {r['e_peak_bar']}; "
              f"90th percentile adverse excursion {r['mae_p90_all']:.2f} ATR",
          "", verdict(r, control),
          "", "rnd p95 is the 95th percentile of RANDOM entries with the same long/short mix",
      "on this same path, per horizon. The verdict uses a stricter figure: the 95th",
      f"percentile of the BEST horizon a random set reaches ({r.get('placebo_max_p95', float('nan')):.3f}),",
      "because the peak bar above was chosen by looking at the data.",
      "E-ratio 1.00 means waiting buys as much adverse as favourable movement;",
      "below 1.00 means adverse excursion exceeds favourable at that horizon.", ""]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--signals", required=True, help="mt5_signals csv export")
    ap.add_argument("--symbol", required=True, help="Deriv symbol for candles, e.g. BOOM500")
    ap.add_argument("--mt5-name", help="symbol string as it appears in the signals file")
    ap.add_argument("--horizon", type=int, default=60, help="bars after entry to follow")
    ap.add_argument("--pages", type=int, default=60)
    ap.add_argument("--gran", type=int, default=60,
                    help="bar size in seconds. Deriv serves a fixed BAR COUNT, so 300 "
                         "reaches five times further back than 60 at the cost of "
                         "resolution. Use it when most signals fall outside the range.")
    ap.add_argument("--cost-bps", type=float, default=2.0,
                    help="round trip in bps, used only to judge whether the floor is "
                         "small enough to matter")
    ap.add_argument("--boot", type=int, default=BOOTSTRAPS)
    ap.add_argument("--control", action="store_true",
                    help="this symbol has no drift by construction; check the pipeline")
    ap.add_argument("--side", choices=("buy", "sell"),
                    help="measure one direction only. A blended sample hides a result "
                         "that belongs to one side: on a spike instrument the two sides "
                         "are not mirror images, so each needs its own profile.")
    a = ap.parse_args(argv)

    from analysis_checker import signal_bridge as sb
    sigs = sb.load_signals_csv(a.signals)
    want = (a.mt5_name or a.symbol).strip().lower()
    sigs = [s for s in sigs if str(s.get("symbol", "")).strip().lower() == want]
    if not sigs:
        raise SystemExit(f"no signals for {want!r} in {a.signals}")
    label = f"{a.symbol} decay profile"
    if a.side:
        keep = 1.0 if a.side == "buy" else -1.0
        before = len(sigs)
        sigs = [s_ for s_ in sigs if float(s_["side"]) == keep]
        if not sigs:
            raise SystemExit(f"no {a.side} signals for {want!r} "
                             f"({before} signals of the other side)")
        label = f"{a.symbol} {a.side.upper()} decay profile"
    if a.gran == 60:
        d, note = sb.minute_candles(a.symbol, a.pages)
        if note:
            print(note)
    else:
        from analysis_checker import walk_forward as wf
        d = wf.load_bars(a.symbol, a.gran, a.pages)
    r = analyse(d, sigs, a.horizon, a.boot, cost_bps=a.cost_bps)
    print(format_report(r, label, a.control))


if __name__ == "__main__":
    main()

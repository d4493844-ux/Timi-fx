#!/usr/bin/env python3
"""
Risk governor for Boom, Crash and Jump: slow the bleed and blunt the spike.

None of this creates an edge. On a fair game no entry rule, exit rule, stop or size changes the average
outcome. What they DO change is how fast the average arrives and how deep the holes are on the way. Four
levers, in the order of how much they actually do:

  1. SIZE TO THE GAP, not to the stop. A spike jumps over a stop and fills past it, so the stop distance is
     not your loss. Position size is the only hard cap. Size from the worst gap ever measured in tick data,
     times a safety factor, not from where you placed the stop.
  2. FRACTIONAL SIZING. Risk a fixed share of CURRENT equity, so every loss shrinks the next position by
     itself. This turns ruin into slow decay: the account can approach zero but never reach it, and the
     bleed rate is proportional to the share. Halve the share and you roughly halve the bleed.
  3. SIPHON. Move a share of every new equity high into an account that never trades. Only the trading
     part decays; the locked part is out of reach of the next spike. This is the one lever that protects
     money rather than rearranging risk.
  4. SESSION CAP. Stop for the session after a set loss, and cap trades per session. This cuts tail days and
     also cuts spread paid, which is the only part of expectancy you control at all.

    python3 research/analysis_checker/risk_governor.py b500.txt --equity 500 --gap-bps 95
    python3 research/analysis_checker/risk_governor.py b500.txt --measure BOOM500      # measure the gap from live ticks

Input file: one trade per line, net return in basis points of the traded value (what risk_sim.py takes).
"""
import argparse
import os
import sys
from typing import Dict, List, Optional, Sequence

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import risk_sim  # noqa: E402

# Worst adverse single-trade move measured in Deriv tick data by synth_scan, in bps of price. These are the
# largest seen in about a day of ticks per symbol, so a larger one is not only possible but expected in time.
MEASURED_GAP_BPS = {
    "BOOM300N": 95.0, "BOOM500": 60.0, "BOOM1000": 55.0,
    "CRASH300N": 95.0, "CRASH500": 60.0, "CRASH1000": 55.0,
    "JD10": 40.0, "JD25": 60.0, "JD50": 90.0, "JD75": 120.0, "JD100": 149.0,
}
DEFAULT_GAP_BPS = 100.0
SAFETY = 2.0          # assume the next spike is twice the worst one measured


# ---------------------------------------------------------------- sizing

def max_exposure(risk_frac: float, gap_bps: float, safety: float = SAFETY) -> float:
    """Largest position value per unit of equity such that one spike of `safety` x `gap_bps` costs at most
    `risk_frac` of the account. This is the cap a stop cannot give you, because spikes fill past the stop."""
    gap = abs(gap_bps) * safety / 1e4
    return float(risk_frac / gap) if gap > 0 else 0.0


DEFAULT_MIN_HALF_LIFE_SESSIONS = 250


def bleed_exposure(net: Sequence[float], min_half_life_trades: float,
                   tail_bps: Optional[float] = None, tail_rate: float = 0.0, hi: float = 50.0) -> float:
    """Largest exposure whose fractional-sizing half-life is still at least `min_half_life_trades`.

    This is the constraint the size cap does NOT cover. Sizing to the spike gap answers "can I survive one
    spike"; it says nothing about the steady loss from a negative average trade. On a strategy that bleeds,
    the bleed binds long before the tail does, and the two have to be enforced together."""
    net = np.asarray(net, float)
    if half_life(net, hi, tail_bps, tail_rate) >= min_half_life_trades:
        return hi                                      # even a huge size lasts: the average trade is not negative
    lo = 1e-6
    if half_life(net, lo, tail_bps, tail_rate) < min_half_life_trades:
        return 0.0                                     # no size is slow enough
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if half_life(net, mid, tail_bps, tail_rate) >= min_half_life_trades:
            lo = mid
        else:
            hi = mid
    return float(lo)


def lot_hint(equity: float, exposure: float, price: float, contract_size: float = 1.0) -> float:
    """Lots the size cap allows. On Deriv synthetics the contract size is 1, so position value = lots x price."""
    value = equity * exposure
    return float(value / (price * contract_size)) if price > 0 else 0.0


def min_safe_equity(min_lot: float, price: float, exposure: float, contract_size: float = 1.0) -> float:
    """Smallest account that can trade ONE minimum lot without breaking the size cap."""
    return float(min_lot * contract_size * price / exposure) if exposure > 0 else float("inf")


def lot_verdict(equity: float, exposure: float, price: float, min_lot: float, contract_size: float = 1.0) -> List[str]:
    """Whether the broker's minimum lot fits inside the size cap, and what the smallest order really costs."""
    allowed = lot_hint(equity, exposure, price, contract_size)
    need = min_safe_equity(min_lot, price, exposure, contract_size)
    forced = min_lot * contract_size * price / equity if equity > 0 else float("inf")
    out = [f"  Price {price:,.2f}, contract size {contract_size:g}: the cap allows {allowed:.3f} lots.",
           f"  Broker minimum is {min_lot:g} lots = {min_lot * contract_size * price:,.0f} of position value."]
    if allowed >= min_lot:
        out.append(f"  That fits. Trade {max(min_lot, round(allowed, 2)):.2f} lots or less.")
    else:
        out += [f"  THAT DOES NOT FIT. The smallest order the broker accepts is {forced:.1f}x your equity, "
                f"which is the top row of the table above.",
                f"  To trade one minimum lot inside the cap you need about {need:,.0f} in the account.",
                f"  Until then, the size that is safe is not available to you on this symbol."]
    return out


def measure_gap(symbol: str, pages: int = 40) -> float:
    """Largest single-tick adverse move in recent tick history, in bps. Needs network access to Deriv."""
    from analysis_checker import tick_scalp as ts
    d = ts.load_ticks(symbol, pages)
    p = d["p"]
    r = np.abs(np.diff(p) / p[:-1])
    return float(r.max() * 1e4)


# ---------------------------------------------------------------- simulation

def _draw(net: np.ndarray, trades: int, sims: int, block: int, rng) -> np.ndarray:
    return risk_sim.shuffle_paths(net, trades, sims, block, rng)


def simulate(net: Sequence[float], exposure: float, trades: int = 2000, sims: int = 1500, block: int = 5,
             session_len: int = 20, daily_cap: Optional[float] = None, siphon: float = 0.0,
             tail_bps: Optional[float] = None, tail_rate: float = 0.0, ruin_dd: float = 0.5,
             seed: int = 17) -> Dict[str, float]:
    """Runs reshuffled trade sequences through the governor. `exposure` is position value per unit of equity.

    daily_cap: fraction of session-start equity that stops the session when lost (None = no cap).
    siphon:    share of every new equity high moved to an account that never trades.
    tail_bps:  replace a share `tail_rate` of trades with a loss this large, to put the real spike gap back in
               (candle data understates it, because the gap happens inside the bar)."""
    net = np.asarray(net, float)
    if len(net) < 2:
        raise ValueError("need at least 2 trades")
    rng = np.random.default_rng(seed)
    r = _draw(net, trades, sims, block, rng)
    if tail_bps and tail_rate > 0:
        hit = rng.random((sims, trades)) < tail_rate
        r = np.where(hit, -abs(tail_bps) / 1e4, r)
    eq = np.ones(sims)
    locked = np.zeros(sims)
    peak_total = np.ones(sims)
    sess_start = np.ones(sims)
    halted = np.zeros(sims, bool)
    maxdd = np.zeros(sims)
    taken = np.zeros(sims)
    for t in range(trades):
        if t % session_len == 0:
            sess_start = eq.copy()
            halted[:] = False
        live = (~halted) & (eq > 1e-9)
        step = np.where(live, 1.0 + exposure * r[:, t], 1.0)
        eq = np.maximum(eq * step, 0.0)
        taken += live
        if daily_cap is not None:
            halted |= eq <= sess_start * (1.0 - daily_cap)
        total = eq + locked
        if siphon > 0:
            new_high = total > peak_total
            gain = np.where(new_high, total - peak_total, 0.0)
            move = np.minimum(gain * siphon, eq)
            locked += move
            eq -= move
            total = eq + locked
        peak_total = np.maximum(peak_total, total)
        maxdd = np.maximum(maxdd, 1.0 - total / peak_total)
    total = eq + locked
    return {"exposure": float(exposure), "trades": trades,
            "median_end": float(np.median(total)), "p10_end": float(np.quantile(total, 0.10)),
            "p90_end": float(np.quantile(total, 0.90)), "p_siphoned": float((locked > 0).mean()),
            "median_locked": float(np.median(locked)), "dd50": float(np.median(maxdd)),
            "dd95": float(np.quantile(maxdd, 0.95)), "p_ruin": float((maxdd >= ruin_dd).mean()),
            "p_below_start": float((total < 1.0).mean()), "trades_taken": float(taken.mean()),
            "half_life": half_life(net, exposure, tail_bps, tail_rate)}


def half_life(net: Sequence[float], exposure: float, tail_bps: Optional[float] = None, tail_rate: float = 0.0) -> float:
    """Trades until fractional sizing halves the account. inf when the average trade is not negative."""
    net = np.asarray(net, float)
    g = np.log(np.maximum(1.0 + exposure * net, 1e-12))
    growth = float(g.mean())
    if tail_bps and tail_rate > 0:
        gt = float(np.log(max(1.0 + exposure * (-abs(tail_bps) / 1e4), 1e-12)))
        growth = (1 - tail_rate) * growth + tail_rate * gt
    return float("inf") if growth >= 0 else float(np.log(0.5) / growth)


# ---------------------------------------------------------------- report

def _fmt_hl(h: float, session_len: int) -> str:
    if not np.isfinite(h):
        return "never (not losing)"
    return f"{h:,.0f} trades ({h / max(session_len, 1):,.0f} sessions)"


def report(net: Sequence[float], symbol: str, equity: float, gap_bps: float, risk_frac: float = 0.01,
           session_len: int = 20, daily_cap: float = 0.02, siphon: float = 0.5, trades: int = 2000,
           sims: int = 1500, price: Optional[float] = None, tail_rate: Optional[float] = None,
           min_lot: Optional[float] = None, contract_size: float = 1.0, safety: float = SAFETY,
           min_half_life_sessions: float = DEFAULT_MIN_HALF_LIFE_SESSIONS,
           compare: Sequence[float] = (10.0, 5.0)) -> str:
    net = np.asarray(net, float)
    cap = max_exposure(risk_frac, gap_bps, safety)
    obs_worst = float(np.abs(net.min()) * 1e4)
    tail_rate = (float((net <= net.min() * 0.999).mean()) if tail_rate is None else tail_rate)
    tail_rate = max(tail_rate, 1.0 / max(len(net), 1))
    lines = [f"RISK GOVERNOR  {symbol}",
             f"{len(net)} past trades, average {net.mean() * 1e4:+.2f} bps, win {(net > 0).mean() * 100:.0f}%, "
             f"worst in this file {obs_worst:.0f} bps.",
             f"Worst spike gap used: {gap_bps:.0f} bps"
             + (f", and sized as if the next one is {gap_bps * safety:.0f} bps ({safety:g}x)."
                if safety != 1.0 else " (taken as the bound itself, no extra multiple)."),
             f"Equity {equity:,.0f}. Risk cap {risk_frac * 100:.1f}% of the account on one spike.", ""]
    spike_cap = cap
    target_trades = min_half_life_sessions * session_len
    bleed_cap = bleed_exposure(net, target_trades, gap_bps, tail_rate)
    cap = min(spike_cap, bleed_cap)
    binds = "the spike" if spike_cap <= bleed_cap else "the bleed"
    lines += ["TWO CAPS, AND THE SMALLER ONE WINS:",
              f"  survive one spike:        {spike_cap:>8.2f}x equity   (one {gap_bps * safety:.0f} bps move costs "
              f"{risk_frac * 100:.1f}% of the account)",
              f"  keep the bleed tolerable: {bleed_cap:>8.2f}x equity   (account still has half its money after "
              f"{min_half_life_sessions:.0f} sessions)",
              f"  {binds.upper()} BINDS. Size cap {cap:.2f}x equity = {equity * cap:,.0f} of position value per trade."]
    if bleed_cap <= 0.0:
        lines.append("  The bleed cap is ZERO: no size at all survives that long, because the average trade loses.")
    elif binds == "the bleed":
        lines.append(f"  Sizing to the spike alone would allow {spike_cap:.2f}x, which halves the account in "
                     f"{_fmt_hl(half_life(net, spike_cap, gap_bps, tail_rate), session_len)}. The spike is not what ruins you here.")
    if price:
        lines += lot_verdict(equity, cap, price, min_lot, contract_size) if min_lot else [
            f"  At a price of {price:,.2f} that is about {lot_hint(equity, cap, price, contract_size):.3f} lots."]
    lines += [f"  A stop cannot do this job: the spike fills past it. Size is the only hard cap.", "",
              "WHAT EACH SETTING DOES (same trades, reshuffled, real spike gap put back in):", "",
              "setting                         median end  worst 10%  best 10%  bad drawdown  lose half  capital halves in"]
    rows = []
    for lev in compare:
        rows.append((f"{lev:.0f}x flat, no caps", simulate(net, lev, trades, sims, session_len=session_len,
                                                           daily_cap=None, siphon=0.0, tail_bps=gap_bps, tail_rate=tail_rate)))
    rows.append((f"{spike_cap:.2f}x spike cap only", simulate(net, spike_cap, trades, sims, session_len=session_len,
                                                              daily_cap=None, siphon=0.0, tail_bps=gap_bps, tail_rate=tail_rate)))
    rows.append((f"{cap:.2f}x both caps", simulate(net, cap, trades, sims, session_len=session_len,
                                                          daily_cap=None, siphon=0.0, tail_bps=gap_bps, tail_rate=tail_rate)))
    rows.append((f"  + session stop at {daily_cap * 100:.0f}%", simulate(net, cap, trades, sims, session_len=session_len,
                                                                        daily_cap=daily_cap, siphon=0.0, tail_bps=gap_bps, tail_rate=tail_rate)))
    rows.append((f"  + siphon {siphon * 100:.0f}% of new highs", simulate(net, cap, trades, sims, session_len=session_len,
                                                                         daily_cap=daily_cap, siphon=siphon, tail_bps=gap_bps, tail_rate=tail_rate)))
    rows.append((f"  + half size ({cap / 2:.2f}x)", simulate(net, cap / 2, trades, sims, session_len=session_len,
                                                             daily_cap=daily_cap, siphon=siphon, tail_bps=gap_bps, tail_rate=tail_rate)))
    for label, s in rows:
        lines.append(f"{label:<30}  {s['median_end']:>9.2f}x  {s['p10_end']:>8.2f}x  {s['p90_end']:>7.2f}x  "
                     f"{s['dd95'] * 100:>11.0f}%  {s['p_ruin'] * 100:>8.1f}%  {_fmt_hl(s['half_life'], session_len)}")
    base, best = rows[0][1], rows[-1][1]
    sized, capped, siph = rows[len(compare) + 1][1], rows[len(compare) + 2][1], rows[len(compare) + 3][1]
    inert = []
    if capped["trades_taken"] > sized["trades_taken"] * 0.98:
        inert.append(f"The session stop almost never fired at {cap:.2f}x: {daily_cap * 100:.0f}% of the account is "
                     f"more than {session_len} trades can lose at that size. It is your protection against a size mistake, "
                     f"not against this strategy. Keep it; it costs nothing.")
    if siph["median_locked"] < 0.02:
        inert.append(f"The siphon moved almost nothing ({siph['median_locked'] * 100:.1f}% of the account) because a losing "
                     f"account rarely makes new highs, so there is nothing to take out. It is worth switching on anyway: it costs "
                     f"nothing, and it is the only mechanism here that turns a good run into money you still have afterwards.")
    if inert:
        lines += [""] + ["NOTE: " + x for x in inert]
    lines += ["", f"Over {trades:,} trades ({trades // max(session_len, 1):,} sessions of {session_len}):",
              f"  {rows[0][0].strip()}: {base['p_ruin'] * 100:.0f}% chance of losing half, capital halves in {_fmt_hl(base['half_life'], session_len)}.",
              f"  governed: {best['p_ruin'] * 100:.0f}% chance of losing half, capital halves in {_fmt_hl(best['half_life'], session_len)}, "
              f"and the worst 10% of runs end at {best['p10_end']:.2f}x instead of {base['p10_end']:.2f}x.",
              "",
              "Read this honestly: every line below the top still ends under 1.00x, because the average trade is",
              "negative. The governor changes how long the money lasts and how deep the holes get. It does not",
              "change the direction. The only setting that keeps money is the siphon, and it keeps it by taking it",
              "out of the market, not by winning it."]
    return "\n".join(lines)


def cached_price(symbol: str) -> Optional[float]:
    """Last close from the candles already downloaded for this symbol, so no network call is needed."""
    from analysis_checker import candles, signal_bridge
    path = os.path.join(signal_bridge.DATA_DIR, f"{symbol.upper()}_1M.csv")
    try:
        d = candles.load_ohlc_csv(path)
        return float(d["close"][-1])
    except Exception:
        return None


def load_trades(spec: str) -> np.ndarray:
    """A trades file, or SYMBOL:SIDE read straight from the saved signal replay."""
    if os.path.exists(spec):
        return risk_sim.load_bps(spec)
    if ":" not in spec:
        raise SystemExit(f"No file {spec}, and it is not in SYMBOL:SIDE form (e.g. BOOM500:SELL).")
    import json
    from analysis_checker import signal_bridge
    sym, _, side = spec.partition(":")
    try:
        with open(signal_bridge.STATUS_PATH) as f:
            groups = json.load(f)["groups"]
    except Exception as e:
        raise SystemExit(f"Could not read the saved replay ({e}). Run signal_bridge.py replay first.")
    hits = [g for g in groups if g["symbol"].upper() == sym.upper() and g["side"].upper() == side.upper() and g.get("net_bps")]
    if not hits:
        have = sorted({f"{g['symbol']}:{g['side']}" for g in groups if g.get("net_bps")})
        raise SystemExit(f"No saved trades for {spec}. Available: {', '.join(have) or 'none (rerun the replay)'}")
    best = max(hits, key=lambda g: len(g["net_bps"]))
    print(f"{len(best['net_bps'])} trades from the saved replay: {best['symbol']} {best['side']} ({best.get('mode', '')})", flush=True)
    return np.array(best["net_bps"], float) / 1e4


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", help="a trades file (one net return in bps per line), or SYMBOL:SIDE to read the saved "
                                 "replay, e.g. BOOM500:SELL or JD50:BUY")
    ap.add_argument("--symbol", default="BOOM500")
    ap.add_argument("--equity", type=float, default=1000.0)
    ap.add_argument("--gap-bps", type=float, default=None, help="worst spike gap in bps; default is the measured table")
    ap.add_argument("--measure", default=None, metavar="SYMBOL", help="measure the gap from live Deriv ticks instead")
    ap.add_argument("--risk", type=float, default=0.01, help="share of the account one spike may cost")
    ap.add_argument("--min-half-life", type=float, default=DEFAULT_MIN_HALF_LIFE_SESSIONS,
                    help="sessions the account must still have half its money after; sets the bleed cap")
    ap.add_argument("--safety", type=float, default=SAFETY,
                    help="multiple applied to the gap; use 1.0 when --gap-bps already comes from tail_bound.py")
    ap.add_argument("--tail-bound", action="store_true",
                    help="measure the gap with tail_bound.py on live ticks instead of the table, and set safety to 1.0")
    ap.add_argument("--session", type=int, default=20, help="trades per session")
    ap.add_argument("--daily-cap", type=float, default=0.02, help="session loss that stops trading for the session")
    ap.add_argument("--siphon", type=float, default=0.5, help="share of each new equity high moved out of the market")
    ap.add_argument("--trades", type=int, default=2000)
    ap.add_argument("--sims", type=int, default=1500)
    ap.add_argument("--price", type=float, default=None, help="current price; omitted, it is read from the cached candles")
    ap.add_argument("--min-lot", type=float, default=None, help="broker minimum volume (MT5: right-click symbol, Specification)")
    ap.add_argument("--contract-size", type=float, default=1.0, help="units per lot; 1 on Deriv synthetics")
    a = ap.parse_args(argv)
    net = load_trades(a.file)
    if ":" in a.file and not os.path.exists(a.file):
        a.symbol = a.file.split(":")[0]
    if a.measure:
        gap = measure_gap(a.measure)
        print(f"measured worst single-tick move on {a.measure}: {gap:.0f} bps", flush=True)
    elif a.tail_bound:
        from analysis_checker import tail_bound as tbnd
        from analysis_checker import tick_scalp as ts
        side = "short" if ":" in a.file and a.file.split(":")[-1].upper() == "SELL" else "long"
        print(f"measuring the tail bound on {a.symbol} ticks (adverse direction: {side}) ...", flush=True)
        r = tbnd.combined_bound(ts.load_ticks(a.symbol, 40)["p"], 1, side)
        gap = r["recommended_bps"]
        a.safety = 1.0
        print(f"tail bound {gap:.1f} bps from {r['recommended_from']} "
              f"({r['safety_vs_observed']:.2f}x the worst move seen)", flush=True)
    else:
        gap = a.gap_bps if a.gap_bps is not None else MEASURED_GAP_BPS.get(a.symbol.upper(), DEFAULT_GAP_BPS)
    price = a.price if a.price is not None else cached_price(a.symbol)
    print(report(net, a.symbol, a.equity, gap, a.risk, a.session, a.daily_cap, a.siphon, a.trades, a.sims, price,
                 min_lot=a.min_lot, contract_size=a.contract_size, safety=a.safety,
                 min_half_life_sessions=a.min_half_life))


if __name__ == "__main__":
    main()

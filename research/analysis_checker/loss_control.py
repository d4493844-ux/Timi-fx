#!/usr/bin/env python3
"""
Choosing the SHAPE of your losses on an instrument that has no edge to find.

On Deriv's Volatility and Step indices, and on Boom and Crash between spikes, the price
has no predictable drift. Doob's optional stopping theorem then fixes the average outcome
of every exit rule at minus the cost, whatever the rule. No stop placement, trailing
distance or clever exit changes it.

What an exit DOES choose, and these are real choices worth making deliberately:

    the size of the worst loss          how often you lose
    how long you are exposed            how deep the drawdown runs
    how much spread you pay per day     how long the losing streaks get

Two identities govern all of it. With X the open P&L, sigma the price volatility per
second, tau the exit time under any rule at all, and c the round-trip cost:

    E[PnL]   = -c                    the average loss is the cost, whatever you do
    Var[PnL] = sigma^2 * E[tau]      the spread of results depends only on holding time

Three things follow, and they are the whole of this module:

 1. The only way to lower the average loss is to pay less cost - fewer trades, or a stop
    wide enough that the spread is small beside it.
 2. The only way to lower variance is to hold for less time. Halving the average hold cuts
    the standard deviation of a trade by 29%.
 3. Everything else is a trade between loss size and loss frequency, with the mean fixed.
    Making one smaller makes the other larger. Pick the one you can carry.

SPIKES BREAK THE STOP, AND THE DIRECTION DECIDES WHO IT BREAKS IT FOR. On Boom the spike
is upward: a long gaps INTO profit and its stop is reached only by the smooth grind
between spikes, so the loss is capped where you put it. A short is the exposed side - the
spike goes straight through the stop and the loss is the stop plus the gap. Crash is the
mirror. Size from the gap, not from the stop, whenever you are on the exposed side.

Every formula here is checked against Monte Carlo in test_loss_control.py rather than
trusted from the page it came from.

    python3 research/analysis_checker/loss_control.py --price 6500 --vol 0.75 --hold 900
    python3 research/analysis_checker/loss_control.py --price 6500 --vol 0.75 \\
        --spike-ticks 500 --side buy --index boom
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from statistics import NormalDist
from typing import Dict, Optional

YEAR_S = 31_536_000.0          # check against realised tick vol before trusting it
BGK = 0.5826                   # Broadie, Glasserman and Kou discrete-monitoring constant
EXP_MAX_DD = math.sqrt(math.pi / 2)   # 1.2533, Magdon-Ismail et al. (2004)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ─────────────────────────────────────────── volatility in price terms

def sigma_price(price: float, annual_vol: float, seconds: float) -> float:
    """One standard deviation of price movement over `seconds`.

    Deriv publishes each Volatility index's annual figure (R_75 is 0.75). This assumes a
    365-day year of continuous ticks; verify once on your own data, because a 252-day
    convention would make every distance here 20% too small.
    """
    if price <= 0 or annual_vol <= 0 or seconds <= 0:
        return 0.0
    return price * annual_vol * math.sqrt(seconds / YEAR_S)


# ─────────────────────────────────────────── fixed stop and target

def bracket(price: float, annual_vol: float, hold_s: float, ratio: float = 1.0) -> Dict:
    """Stop and target distances that give an AVERAGE hold of `hold_s` seconds.

    Choosing the holding time first is the right way round: holding time is the only thing
    that moves variance, so it is the decision, and the distances follow from it.
    """
    if hold_s <= 0 or ratio <= 0:
        raise ValueError("hold_s and ratio must be positive")
    s1 = sigma_price(price, annual_vol, 1.0)
    a = s1 * math.sqrt(hold_s / ratio)
    return {"stop": a, "target": ratio * a, "ratio": ratio, "sigma_s": s1}


def bracket_stats(stop: float, target: float, sigma_s: float) -> Dict:
    """Gambler's ruin on a driftless walk. Exact, not an approximation."""
    a, b = float(stop), float(target)
    if a <= 0 or b <= 0 or sigma_s <= 0:
        raise ValueError("stop, target and sigma_s must be positive")
    return {
        "p_target": a / (a + b),
        "p_stop": b / (a + b),
        "loss_size": a,
        "mean_hold_s": a * b / (sigma_s ** 2),
        "sd": math.sqrt(a * b),
        "expectancy": 0.0,                 # before cost, always
    }


def longest_losing_run(n_trades: int, loss_prob: float) -> float:
    """Schilling (1990). The streak to size for, not the one you hope for."""
    if not 0 < loss_prob < 1 or n_trades < 1:
        return float("nan")
    return math.log(n_trades * (1 - loss_prob)) / math.log(1 / loss_prob)


# ─────────────────────────────────────────── a stop ordinary trades rarely touch

def disaster_stop(price: float, annual_vol: float, horizon_s: float,
                  touch_p: float = 0.10) -> float:
    """A stop touched in only `touch_p` of windows of `horizon_s`, by the reflection
    principle: P(max adverse >= m) = 2(1 - Phi(m / sigma_T)).

    Pair it with a time stop. The clock does the routine exits; this only catches disasters.
    """
    if not 0 < touch_p < 1:
        raise ValueError("touch_p must be between 0 and 1")
    return sigma_price(price, annual_vol, horizon_s) * NormalDist().inv_cdf(1 - touch_p / 2)


def touch_prob(move: float, price: float, annual_vol: float, horizon_s: float) -> float:
    """The other direction: how often a stop `move` away is touched within the horizon."""
    s = sigma_price(price, annual_vol, horizon_s)
    if s <= 0:
        return float("nan")
    return min(1.0, 2.0 * (1.0 - NormalDist().cdf(move / s)))


# ─────────────────────────────────────────── breakeven stop and trailing stop

def breakeven_stats(stop: float, target: float, move_at: float) -> Dict:
    """Move the stop to entry once `move_at` in profit. Fewer losses, same loss size.

    The scratch is not free: on MT5 a stop at the exact entry price still closes down by
    the spread, so place it at entry plus the spread if you want a true scratch.
    """
    a, b, k = float(stop), float(target), float(move_at)
    if not 0 < k < b or a <= 0:
        raise ValueError("need 0 < move_at < target and a positive stop")
    p_loss = k / (a + k)
    reached = a / (a + k)
    p_win = reached * (k / b)
    p_scratch = reached * (1 - k / b)
    var = p_loss * a * a + p_win * b * b
    return {"p_loss": p_loss, "p_scratch": p_scratch, "p_win": p_win,
            "loss_size": a, "sd": math.sqrt(var), "expectancy": p_win * b - p_loss * a}


def trailing_stats(trail: float, sigma_s: float) -> Dict:
    """Taylor (1975), Lehoczky (1977): on a driftless walk the best profit reached before a
    trailing stop of `trail` is hit is exponential with mean `trail`.

    So the loss is never worse than `trail`, you lose 63.2% of the time, winners are
    uncapped, and the average is still zero. Against a 1:1 bracket at the same distance it
    has the same worst loss, the same standard deviation and the same average hold - it
    simply loses more often and pays for it with a long right tail.
    """
    d = float(trail)
    if d <= 0 or sigma_s <= 0:
        raise ValueError("trail and sigma_s must be positive")
    return {"p_loss": 1 - math.exp(-1), "worst_loss": d, "sd": d,
            "mean_hold_s": d * d / (sigma_s ** 2), "expectancy": 0.0}


# ─────────────────────────────────────────── discrete ticks and cost

def overshoot(price: float, annual_vol: float, tick_seconds: float = 2.0) -> float:
    """A stop checked once per tick is crossed by about 0.5826 tick standard deviations.

    Budget the fill as stop + overshoot + spread. Step indices move in whole fixed steps,
    so a stop on a step boundary has no overshoot at all.
    """
    return BGK * sigma_price(price, annual_vol, tick_seconds)


def cost_in_r(stop: float, spread: float) -> float:
    """The whole average loss, expressed in units of risk. There is nothing else."""
    return float("inf") if stop <= 0 else spread / stop


def cost_ok(stop: float, spread: float, max_cost_r: float = 0.05) -> bool:
    """A stop of 20 spreads costs 0.05R per trade. Below that, skip the trade."""
    return cost_in_r(stop, spread) <= max_cost_r


def min_stop_for_cost(spread: float, max_cost_r: float = 0.05) -> float:
    return spread / max_cost_r if max_cost_r > 0 else float("inf")


# ─────────────────────────────────────────── spikes and jumps

def spike_prob(mean_ticks: float, n_ticks: float) -> float:
    """Chance of at least one spike in `n_ticks`, for arrivals every `mean_ticks`."""
    if mean_ticks <= 0 or n_ticks <= 0:
        return 0.0
    return 1.0 - (1.0 - 1.0 / mean_ticks) ** n_ticks


def spike_prob_minutes(mean_ticks: float, minutes: float, ticks_per_sec: float = 1.0) -> float:
    return spike_prob(mean_ticks, minutes * 60.0 * ticks_per_sec)


def spike_exposed(index: str, side: str) -> Optional[bool]:
    """Is this side the one the spike gaps THROUGH the stop on?

    Boom spikes up, Crash spikes down. On Boom a long gaps into profit and its stop is
    reached only by the smooth grind, so the loss is capped where it was placed; a short is
    exposed. Crash is the mirror. Jump moves either way, so both sides are exposed.
    """
    fam, s = index.strip().lower(), side.strip().lower()
    if s not in ("buy", "sell", "long", "short"):
        return None
    long_side = s in ("buy", "long")
    if fam.startswith("boom"):
        return not long_side
    if fam.startswith("crash"):
        return long_side
    if fam.startswith("jump") or fam.startswith("dex"):
        return True
    return False


# ─────────────────────────────────────────── sizing, drawdown, ruin

def position_size(equity: float, floor: float, risk_frac: float, stop: float,
                  gap_allowance: float, value_per_unit_per_lot: float) -> Dict:
    """Floor sizing (Grossman and Zhou 1993) with a gap allowance.

    Risk a fraction of equity ABOVE a floor you choose, not of total equity: the stake
    shrinks to nothing as equity approaches the floor, so the floor is never breached.
    And size from stop PLUS gap, because on the exposed side of a spike index the stop is
    not where you actually get out.
    """
    budget = risk_frac * max(equity - floor, 0.0)
    effective = stop + max(gap_allowance, 0.0)
    if effective <= 0 or value_per_unit_per_lot <= 0:
        return {"budget": budget, "lots": 0.0, "effective_stop": effective}
    return {"budget": budget, "effective_stop": effective,
            "lots": budget / (effective * value_per_unit_per_lot)}


def growth_drag(risk_frac: float, cost_r: float, sd_r: float) -> Dict:
    """With no edge the growth-optimal stake is zero; any stake loses at this rate."""
    g = -risk_frac * cost_r - 0.5 * (risk_frac ** 2) * (sd_r ** 2)
    halve = float("inf") if g >= 0 else math.log(0.5) / g
    return {"growth_per_trade": g, "trades_to_halve": halve}


def expected_max_drawdown(risk_frac: float, sd_r: float, n_trades: int,
                          cost_r: float = 0.0) -> Dict:
    """Noise alone digs a drawdown of about 1.25 * f * sd_R * sqrt(N), plus the cost drift.

    It grows with the SQUARE ROOT of trade count, so it is the stake that controls it, not
    the number of trades.
    """
    noise = EXP_MAX_DD * risk_frac * sd_r * math.sqrt(max(n_trades, 0))
    drift = risk_frac * cost_r * n_trades
    return {"from_noise": noise, "from_cost": drift, "total": noise + drift}


# ─────────────────────────────────────────── the comparison that matters

def compare_designs(price: float, annual_vol: float, hold_s: float, spread: float) -> Dict:
    """Every design at the same average hold, so the comparison is like for like."""
    out = {}
    for name, ratio in (("bracket 1:1", 1.0), ("bracket 1:2", 2.0), ("bracket 2:1", 0.5)):
        br = bracket(price, annual_vol, hold_s, ratio)
        st = bracket_stats(br["stop"], br["target"], br["sigma_s"])
        st.update(stop=br["stop"], target=br["target"],
                  cost_r=cost_in_r(br["stop"], spread),
                  streak_200=longest_losing_run(200, st["p_stop"]))
        out[name] = st
    base = bracket(price, annual_vol, hold_s, 1.0)
    be = breakeven_stats(base["stop"], base["target"], base["stop"] / 2)
    be.update(stop=base["stop"], target=base["target"],
              p_stop=be["p_loss"], p_target=be["p_win"],
              cost_r=cost_in_r(base["stop"], spread),
              streak_200=longest_losing_run(200, be["p_loss"]),
              mean_hold_s=float("nan"))
    out["breakeven at 0.5R"] = be
    tr = trailing_stats(base["stop"], base["sigma_s"])
    tr.update(stop=base["stop"], target=float("nan"), p_stop=tr["p_loss"],
              p_target=1 - tr["p_loss"], loss_size=base["stop"],
              cost_r=cost_in_r(base["stop"], spread),
              streak_200=longest_losing_run(200, tr["p_loss"]))
    out["trailing at 1R"] = tr
    return out


def format_report(price: float, annual_vol: float, hold_s: float, spread: float,
                  index: str = "", side: str = "", spike_ticks: float = 0.0) -> str:
    L = [f"\nprice {price:,.2f}   annual vol {annual_vol:.0%}   "
         f"target hold {hold_s/60:.0f} min   spread {spread:.4f}",
         f"1 sd over the hold: {sigma_price(price, annual_vol, hold_s):.4f}   "
         f"tick overshoot: {overshoot(price, annual_vol):.4f}",
         "",
         "Every design below has the SAME average outcome before cost. They differ only",
         "in how the losing is arranged.", ""]
    L.append(f"{'design':<20} {'stop':>9} {'target':>9} {'lose':>6} {'cost':>7} "
             f"{'sd':>8} {'streak':>7}")
    L.append("-" * 70)
    for name, st in compare_designs(price, annual_vol, hold_s, spread).items():
        tgt = f"{st['target']:>9.3f}" if st["target"] == st["target"] else f"{'-':>9}"
        L.append(f"{name:<20} {st['stop']:>9.3f} {tgt} {st['p_stop']:>5.0%} "
                 f"{st['cost_r']:>6.3f}R {st['sd']:>8.3f} {st['streak_200']:>7.1f}")
    L += ["", f"'streak' is the longest losing run to expect in 200 trades.",
          f"'cost' is the average loss per trade in R. It is the ONLY term you can lower."]

    ms = min_stop_for_cost(spread)
    L.append(f"\nA stop under {ms:.3f} pays more than 5% of R in spread. "
             f"{'That is fine here.' if bracket(price, annual_vol, hold_s)['stop'] >= ms else 'The brackets above breach it.'}")
    L.append(f"Disaster stop touched in 10% of {hold_s/60:.0f}-minute windows: "
             f"{disaster_stop(price, annual_vol, hold_s, 0.10):.3f}")

    if spike_ticks > 0:
        L += ["", f"Spike arrivals every {spike_ticks:.0f} ticks:"]
        for m in (1, 3, 5, 15, 60):
            L.append(f"   {m:>2} min hold -> {spike_prob_minutes(spike_ticks, m)*100:5.1f}% "
                     f"chance of a spike inside the trade")
        if index and side:
            ex = spike_exposed(index, side)
            if ex is True:
                L += ["", f"{side.upper()} on {index.upper()} is the EXPOSED side: the spike gaps",
                      "THROUGH the stop, so the loss is the stop plus the gap and no stop",
                      "placement caps it. Size from stop + gap, not from stop."]
            elif ex is False:
                L += ["", f"{side.upper()} on {index.upper()} is the protected side: the spike gaps",
                      "INTO profit and the stop is reached only by the grind between spikes,",
                      "which does not gap. Losses should land at the stop you placed."]
    L.append("")
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--price", type=float, required=True)
    ap.add_argument("--vol", type=float, required=True, help="annual volatility, 0.75 for R_75")
    ap.add_argument("--hold", type=float, default=900.0, help="target average hold, seconds")
    ap.add_argument("--spread", type=float, default=0.0, help="round trip in price units")
    ap.add_argument("--index", default="", help="boom, crash, jump, dex or a volatility index")
    ap.add_argument("--side", default="", help="buy or sell")
    ap.add_argument("--spike-ticks", type=float, default=0.0, help="mean ticks between spikes")
    a = ap.parse_args(argv)
    spread = a.spread if a.spread > 0 else a.price * 2e-4
    print(format_report(a.price, a.vol, a.hold, spread, a.index, a.side, a.spike_ticks))


if __name__ == "__main__":
    main()

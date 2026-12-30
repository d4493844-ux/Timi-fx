#!/usr/bin/env python3
"""
Signal life (half-life) calculator for Boom and Crash trades on the exposed side
(SELL on Boom, BUY on Crash), and a replay of Samuel's own trades with and without it.

This is the Python twin of the "Signal life" block in mt5/TIMI_ExitManager2.mq5 (v2.20).
Both compute the same three numbers for an open trade, from live measurements only:

  pace        how fast the trade is earning between spikes, net of the small spikes
              that knock it back without stopping it (price units per second)
  half-life   minutes until half of the trades in this exact spot would be stopped by
              a spike big enough to clear the cushion left to the stop
  survival    the chance the trade lives until it is safe: until it reaches the
              exit manager's hand-off (where the stop locks into profit), or until
              TIMI's own phase-1 clock ends, whichever comes first

The signal is spent when survival drops below 50%. At that point the trade is more
likely to die than to get to safety, so the exit manager closes it where it stands.
The 50% is the definition of a half-life, not a number fitted to past losses.

What it can and cannot do. On a fair Boom index the average result of a trade is fixed
by its entry; no exit rule moves it (Doob's optional stopping theorem). What an exit
changes is the shape: how many losses run past the stop, and how many winners there are.
The replay reports exactly that, on the same simulated price paths with and without the
rule, so the difference is the rule and nothing else.

    python3 research/analysis_checker/signal_life.py --trades timi_trades.csv --paths 200
"""

from __future__ import annotations

import argparse
import csv
import math
import random
import re
import statistics as st
from typing import Dict, List, Optional, Sequence, Tuple

TICK_SEC = 1.0            # Boom and Crash print one tick a second
SPREAD_POINT = 0.001      # Boom 500 point size; the log stores spread in points
SURVIVE = 0.50            # spent below this; the meaning of "half"
CLOCK_500_MIN = 8.3       # TIMI's phase-1 clock on Boom 500 SELLs (every open since Dec 18)
KEEP_R = 0.25             # TIMI keeps a trade past the clock while profit >= 0.25 R
PATH_R = 0.0              # no-path test: spent when even the best case by the clock is a loss
AGE_LIMIT_SEC = 1800      # exit manager phase-2 age limit, exposed side, 500 indices
CHECK_SEC = 5             # the exit manager checks every 5 seconds


# --------------------------------------------------------------------------- calculator

def spike_tail(spikes: Sequence[float], cushion: float) -> Tuple[float, float]:
    """Share of measured spikes bigger than the cushion, and the average contribution
    of the ones that are not (E[J; J <= cushion])."""
    n = len(spikes)
    if n == 0:
        return 0.0, 0.0
    big = sum(1 for j in spikes if j > cushion)
    small = sum(j for j in spikes if j <= cushion)
    return big / n, small / n


def life(profit: float, cushion: float, safe: float, age_s: float, clock_s: float,
         drift: float, lam: float, spikes: Sequence[float],
         r_units: float = 0.0, keep_r: float = PATH_R) -> Dict[str, float]:
    """One reading of the calculator.

    profit   open profit in price units, at the price the trade would close at
    cushion  distance from that price to the stop, price units
    safe     open profit at which the exit manager takes over and locks the stop
    age_s    seconds since the trade opened
    clock_s  TIMI's phase-1 clock for this trade, seconds
    drift    grind in the trade's favour between spikes, price units per second
    lam      spikes per second
    spikes   measured spike sizes, price units
    r_units  the trade's R (initial stop distance); with it, v2.21's no-path test runs:
             a trade that cannot be back at break-even by TIMI's clock, even with no
             more spikes, is spent: it can only finish as a loss
    """
    out = {"pace": 0.0, "half_life_min": float("inf"), "survive": 1.0, "window_s": 0.0, "no_path": 0.0}
    left = clock_s - age_s
    if r_units > 0 and left > 0 and profit < safe and profit + drift * left < keep_r * r_units:
        out.update(survive=0.0, no_path=1.0)
        return out
    if cushion <= 0:
        out.update(survive=0.0, half_life_min=0.0)
        return out
    pbig, small = spike_tail(spikes, cushion)
    pace = drift - lam * small
    out["pace"] = pace
    rate = lam * pbig                                  # deadly spikes per second
    if rate > 0:
        out["half_life_min"] = math.log(2) / rate / 60.0
    else:
        # No measured spike reaches the stop, so nothing can spike it out. pace is
        # exactly zero here, which would otherwise fall through to the pace test and
        # close a winning trade. Safety, not exhaustion: hold it.
        return out
    need = safe - profit
    if need <= 0:
        return out                                     # already safe: nothing to do
    if pace <= 0:
        out["survive"] = 0.0                           # it cannot get there at all
        return out
    t_need = need / pace
    left = clock_s - age_s
    window = min(t_need, left) if left > 0 else t_need
    out["window_s"] = window
    out["survive"] = math.exp(-rate * window)
    return out


def spent(reading: Dict[str, float], survive: float = SURVIVE) -> bool:
    return reading["survive"] < survive


# --------------------------------------------------------------------------- the log

def read_trades(path: str) -> Tuple[List[Dict], Dict[str, float]]:
    """Boom 500 SELL opens (with their plan) and the spike sizes TIMI measured live."""
    opens, med, p90 = [], [], []
    with open(path, newline="") as f:
        for r in csv.reader(f):
            if len(r) < 9 or r[0] == "time":
                continue
            ev, sym = r[1], r[2]
            if not sym.startswith("Boom 500"):
                continue
            rest = ",".join(r[8:])
            if ev == "sizing":
                m1 = re.search(r"med_u=([\d.]+)", rest)
                m2 = re.search(r"p90_u=([\d.]+)", rest)
                if m1 and m2:
                    med.append(float(m1.group(1)))
                    p90.append(float(m2.group(1)))
            elif ev == "open" and r[3] == "SELL" and "clock=" in rest:
                entry, sl, tp = float(r[5]), float(r[6]), float(r[7])
                opens.append(dict(stop_u=abs(sl - entry), tgt_u=abs(entry - tp),
                                  spread_u=float(r[8]) * SPREAD_POINT, lots=float(r[4]), t=r[0]))
    cal = {"med": st.median(med) if med else 6.1, "p90": st.median(p90) if p90 else 11.3}
    return opens, cal


# --------------------------------------------------------------------------- the index

class Boom500:
    """Fair Boom 500: one tick a second, a spike on 1 tick in 500, lognormal spike size
    with TIMI's measured median and 90th percentile, drift set so the average change is
    zero, small noise between spikes (0.1 units a minute, from the repo's 1-minute file)."""

    def __init__(self, med: float, p90: float, n_meas: int = 200, seed: int = 7):
        self.med, self.sig = med, math.log(p90 / med) / 1.2816
        self.lam = 1.0 / 500.0
        self.ej = med * math.exp(self.sig ** 2 / 2)
        self.drift = self.lam * self.ej
        self.noise = 0.10 / math.sqrt(60.0)
        rng = random.Random(seed)
        # what the exit manager would have measured: a finite sample of spikes
        self.measured = sorted(self.spike(rng) for _ in range(n_meas))

    def spike(self, rng: random.Random) -> float:
        return self.med * math.exp(self.sig * rng.gauss(0.0, 1.0))


def run_trade(tr: Dict, ix: Boom500, rng: random.Random, use_life: bool) -> Tuple[float, int, str]:
    """One SELL under today's plan: TIMI stop, exit manager target (average jump + cost),
    hand-off at median jump + cost with the stop locked at entry + cost, TIMI's clock at
    8.3 minutes that keeps the trade only while it is 0.25 R up. Returns profit in units."""
    stop_u, sp = tr["stop_u"], tr["spread_u"]
    target = min(tr["tgt_u"], ix.ej + sp)
    safe = ix.med + sp
    clock = CLOCK_500_MIN * 60.0
    p = 0.0
    running = False
    for s in range(1, 4 * 3600):
        if rng.random() < ix.lam:
            p -= ix.spike(rng)
        else:
            p += ix.drift + ix.noise * rng.gauss(0.0, 1.0)
        prof = p - sp
        if not running and prof <= -stop_u:
            return prof, s, "stop"
        if running and prof <= sp:
            return prof, s, "lock"
        if prof >= target:
            return target, s, "target"
        if not running and prof >= safe:
            running = True
        if not running and s >= clock and prof / stop_u < KEEP_R:
            return prof, s, "clock"
        if running and s >= AGE_LIMIT_SEC:
            return prof, s, "age"
        if use_life and not running and s % CHECK_SEC == 0:
            rd = life(prof, stop_u + prof, safe, s, clock, ix.drift, ix.lam, ix.measured, stop_u)
            if spent(rd):
                return prof, s, "life"
    return p - sp, s, "end"


def replay(trades: Sequence[Dict], ix: Boom500, paths: int) -> Dict[str, Dict]:
    out = {}
    for name, use in (("today", False), ("with signal life", True)):
        usd, R, ex = [], [], {}
        for i, tr in enumerate(trades):
            for m in range(paths):
                rng = random.Random(i * 100003 + m)      # same paths for both plans
                prof, _, why = run_trade(tr, ix, rng, use)
                usd.append(prof * tr["lots"])
                R.append(prof / tr["stop_u"])
                ex[why] = ex.get(why, 0) + 1
        k = float(paths)
        out[name] = dict(
            net=sum(usd) / k,
            lost=-sum(x for x in usd if x < 0) / k,
            won=sum(x for x in usd if x > 0) / k,
            winners=sum(1 for x in R if x > 0) / k,
            past_stop=sum(1 for x in R if x <= -1.0) / k,
            exits={e: v / k for e, v in sorted(ex.items())},
        )
    return out


def main(argv: Optional[Sequence[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--trades", required=True, help="timi_trades.csv from the TIMI EA")
    ap.add_argument("--paths", type=int, default=200, help="price paths per trade")
    a = ap.parse_args(argv)
    trades, cal = read_trades(a.trades)
    ix = Boom500(cal["med"], cal["p90"])
    n = len(trades)
    print(f"{n} Boom 500 SELLs on the 8.3-minute clock. Spikes as TIMI measured them: "
          f"median {cal['med']:.1f}, 90th percentile {cal['p90']:.1f} units.")
    print(f"Grind {ix.drift * 60:.2f} units a minute; a fresh SELL with a 9.6-unit stop has a "
          f"half-life of {life(0, 9.6, 99, 0, 0, ix.drift, ix.lam, ix.measured)['half_life_min']:.0f} minutes.")
    res = replay(trades, ix, a.paths)
    for name, r in res.items():
        print(f"{name:17s} net ${r['net']:8.0f}  lost on losers ${r['lost']:6.0f}  won on winners ${r['won']:6.0f}  "
              f"winners {r['winners']:5.0f}  losses past the stop {r['past_stop']:5.0f}  exits {r['exits']}")


if __name__ == "__main__":
    main()

"""
Boom 500 entry timing and exit placement: the tests that decide the rules.

Nothing here changes how TIMI trades. It measures three things and writes the answers
where the server can read them:

  A2  Does the spike clock have memory? Every entry gate on Boom 500 assumes it does.
      The belief came from about 20 spike gaps, and 20 gaps cannot tell a memoryless
      clock from a remembering one - the same measure lands anywhere from 0.67 to 1.26
      on a clock with no memory at all. Settled here on 200+ gaps with a test built for
      the question (Hollander and Proschan 1972) rather than one number.

  A3  How far past the stop does a spike carry, and does the grind pay for the spikes?
      Ruin theory says the overshoot past a level does not depend on where the level
      sits: a SELL loses the stop plus about one whole spike wherever the stop is.

  A4  Every candidate rule replayed on the SAME entries and the SAME recorded ticks,
      against coin-flip entries, with a luck band from reshuffling. Rules have been
      changed on 12 to 30 trades; with results varying by about $20 a trade, 20 trades
      wobble $4.50 by luck alone, which is wider than the gap between any two rules.

Units are PRICE UNITS everywhere (6397.015 -> 6418.394 = 21.379), never MT5 points.
A spike is an up tick larger than 5x the MEDIAN absolute tick move over the last 600
ticks - the same rule the exit manager applies, so the two agree on what a spike is.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
import os
import random
from typing import Dict, List, Optional, Sequence, Tuple

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
TICKS_CSV = os.path.join(DATA_DIR, "boom500_ticks.csv")

SPIKE_MULT = 5.0          # an up tick this many times the rolling median counts as a spike
SPIKE_WINDOW = 600        # ticks the median is taken over
ROUND_TRIP_SPREAD = 1.26  # price units, replaced by the measured value when available

# The two horizons the entry gates care about, in ticks. Boom 500 ticks about once a
# second, so 180 ticks is the 3-minute SELL and 498 the 8.3-minute one.
H_SHORT = 180
H_LONG = 498
AGE_BUCKETS = [(0, 100), (100, 250), (250, 400), (400, 10 ** 9)]


# ─────────────────────────────────────────────────────────────────────────────
# A1  ticks
# ─────────────────────────────────────────────────────────────────────────────
def save_ticks(path: str, times: Sequence[int], prices: Sequence[float]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["epoch", "quote"])
        for t, p in zip(times, prices):
            w.writerow([int(t), repr(float(p))])


def load_ticks(path: str = TICKS_CSV) -> Tuple[List[int], List[float]]:
    times: List[int] = []
    prices: List[float] = []
    with open(path) as fh:
        r = csv.reader(fh)
        head = next(r, None)
        if head and head[0].strip().lower() not in ("epoch", "time"):
            fh.seek(0)
            r = csv.reader(fh)
        for row in r:
            if len(row) < 2:
                continue
            try:
                times.append(int(float(row[0])))
                prices.append(float(row[1]))
            except ValueError:
                continue
    return times, prices


async def _fetch_async(symbol: str, want: int, end_from: Optional[int],
                       stop_at: Optional[int] = None) -> List[dict]:
    """Walk backwards in pages of 5000, the same endpoint and paging deriv_history uses."""
    import websockets  # imported here so the statistics run without the package

    from .deriv_history import PAGE, PAGE_DELAY, URLS  # type: ignore

    out: List[dict] = []
    end: object = end_from if end_from else "latest"
    last_err = None
    for url in URLS:
        try:
            async with websockets.connect(url, ping_interval=None, open_timeout=20) as ws:
                while len(out) < want:
                    req = {"ticks_history": symbol, "adjust_start_time": 1,
                           "count": min(PAGE, want - len(out)), "end": end, "style": "ticks"}
                    await ws.send(json.dumps(req))
                    msg = json.loads(await ws.recv())
                    if "error" in msg:
                        raise RuntimeError(msg["error"].get("message", "deriv error"))
                    hist = msg.get("history") or {}
                    ts = hist.get("times") or []
                    px = hist.get("prices") or []
                    if not ts:
                        break
                    out = [{"epoch": int(a), "quote": float(b)} for a, b in zip(ts, px)] + out
                    end = int(ts[0]) - 1
                    if stop_at is not None and int(ts[0]) <= stop_at:
                        break                         # reached the ticks already saved
                    print(f"  {len(out)} ticks", end="\r", flush=True)
                    import asyncio
                    await asyncio.sleep(PAGE_DELAY)
            return out
        except Exception as exc:                       # try the next endpoint
            last_err = exc
            continue
    raise RuntimeError(f"could not fetch ticks: {last_err}")


def fetch_ticks(symbol: str = "BOOM500", count: int = 150_000,
                append: bool = False) -> Tuple[List[int], List[float]]:
    """
    One stitched series, no window cuts. The memory test is about gaps BETWEEN spikes,
    and a gap that straddles a window boundary is silently dropped if the series is read
    in windows - which is part of how the original 20-gap reading came about.
    """
    import asyncio

    end_from = None
    old_t: List[int] = []
    old_p: List[float] = []
    if append and os.path.exists(TICKS_CSV):
        old_t, old_p = load_ticks(TICKS_CSV)
        print(f"  {len(old_t)} ticks already saved, fetching the new ticks since then")

    stop_at = old_t[-1] if old_t else None
    rows = asyncio.run(_fetch_async(symbol, count, end_from, stop_at))
    if old_t and rows and rows[0]["epoch"] > old_t[-1] + 30:
        print(f"\n  WARNING: {rows[0]['epoch'] - old_t[-1]}s of ticks were not recorded between"
              " runs (more than --ticks back). The analysis uses the longest unbroken stretch.")
    times = [r["epoch"] for r in rows]
    prices = [r["quote"] for r in rows]

    if old_t:
        merged = dict(zip(old_t, old_p))
        merged.update(dict(zip(times, prices)))
        keys = sorted(merged)
        times = keys
        prices = [merged[k] for k in keys]

    save_ticks(TICKS_CSV, times, prices)
    print(f"\n  saved {len(times)} ticks to {TICKS_CSV}")
    return times, prices


# ─────────────────────────────────────────────────────────────────────────────
# spikes
# ─────────────────────────────────────────────────────────────────────────────
def _running_median_abs(moves: Sequence[float], i: int, window: int) -> float:
    lo = max(0, i - window)
    seg = sorted(abs(m) for m in moves[lo:i])
    if not seg:
        return 0.0
    n = len(seg)
    return seg[n // 2] if n % 2 else 0.5 * (seg[n // 2 - 1] + seg[n // 2])


def find_spikes(prices: Sequence[float], mult: float = SPIKE_MULT,
                window: int = SPIKE_WINDOW) -> Tuple[List[int], List[float]]:
    """
    Indices and sizes of up-spikes. The threshold is the ROLLING median of recent
    absolute tick moves, recomputed as the series advances, so a quiet stretch and a
    busy one are judged on their own scale.
    """
    if len(prices) < window + 2:
        return [], []
    moves = [prices[i] - prices[i - 1] for i in range(1, len(prices))]

    idx: List[int] = []
    size: List[float] = []
    # An incremental sorted window: inserting and removing one value per step keeps this
    # O(n log w) instead of re-sorting 600 values at every tick.
    from collections import deque
    win: deque = deque()
    ordered: List[float] = []
    for i, m in enumerate(moves):
        if len(ordered) >= window // 2:
            n = len(ordered)
            med = ordered[n // 2] if n % 2 else 0.5 * (ordered[n // 2 - 1] + ordered[n // 2])
            if med > 0 and m > mult * med:
                idx.append(i + 1)                      # index into prices
                size.append(m)
        a = abs(m)
        bisect.insort(ordered, a)
        win.append(a)
        if len(win) > window:
            old = win.popleft()
            k = bisect.bisect_left(ordered, old)
            if k < len(ordered) and ordered[k] == old:
                ordered.pop(k)
    return idx, size


def spike_gaps(spike_idx: Sequence[int]) -> List[int]:
    return [spike_idx[i] - spike_idx[i - 1] for i in range(1, len(spike_idx))]


# ─────────────────────────────────────────────────────────────────────────────
# A2  does the spike clock have memory?
# ─────────────────────────────────────────────────────────────────────────────
def norm_cdf(z: float) -> float:
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def hollander_proschan_nbu(gaps: Sequence[float]) -> Tuple[float, float, float]:
    """
    Hollander and Proschan's test for "new better than used" (1972).

    It asks the reliability question directly: is an interval that has already run a
    while MORE likely to end soon than a fresh one? It compares, over every triple,
    how often one interval outlasts two others put together. On a memoryless clock
    that happens exactly a quarter of the time. Rising hazard - the spike getting more
    likely the longer it has been away - pushes it below a quarter.

    Returns (J, z, p_nbu). A small p_nbu is evidence FOR rising hazard, which is the
    thing the entry gates are built on and which the two-window reading never
    established.
    """
    x = sorted(float(g) for g in gaps if g > 0)
    n = len(x)
    if n < 4:
        return 0.25, 0.0, 1.0
    total = 0
    for j in range(n):
        xj = x[j]
        for k in range(j + 1, n):
            s = xj + x[k]
            # Every X_i above the sum is a hit. X_i > X_j + X_k rules out i == j and
            # i == k on its own, since all gaps are positive, so no self-exclusion.
            cnt = n - bisect.bisect_right(x, s)
            total += 2 * cnt                      # (j,k) and (k,j) are both ordered pairs
    denom = n * (n - 1) * (n - 2)
    j_stat = total / denom if denom else 0.25
    sigma = math.sqrt(5.0 / 432.0)
    z = math.sqrt(n) * (j_stat - 0.25) / sigma
    return j_stat, z, norm_cdf(z)


def ttt_curve(gaps: Sequence[float], points: int = 50) -> List[Tuple[float, float]]:
    """
    Barlow's total-time-on-test curve. On a memoryless clock it tracks the 45-degree
    line; with the spike getting more likely as it ages the curve bows ABOVE the line.
    It is the picture behind the test above, and it fails visibly rather than quietly.
    """
    x = sorted(float(g) for g in gaps if g > 0)
    n = len(x)
    if n < 3:
        return []
    tt: List[float] = []
    run = 0.0
    prev = 0.0
    for i, xi in enumerate(x):
        run += (n - i) * (xi - prev)
        prev = xi
        tt.append(run)
    total = tt[-1] or 1.0
    step = max(1, n // points)
    return [((i + 1) / n, tt[i] / total) for i in range(0, n, step)]


def bucket_hazards(spike_idx: Sequence[int], n_ticks: int,
                   horizons: Sequence[int] = (H_SHORT, H_LONG),
                   buckets: Sequence[Tuple[int, int]] = tuple(AGE_BUCKETS),
                   ) -> Dict[str, Dict[str, float]]:
    """
    The number the entry gates actually need: entering at this age since the last
    spike, how often does a spike arrive within the next 3 or 8.3 minutes?

    Works from spike positions alone, so the same function measures the real series and
    the simulated memoryless ones it is compared against.

    Counted one gap at a time rather than one tick at a time. Inside a gap of g ticks,
    the ticks at ages lo..hi-1 all fall in a bucket, and of those the ones within h of
    the next spike are the ages from g-h up. That gives exactly what walking every tick
    gives, about a thousand times faster, which matters because the no-memory band runs
    it on 1000 simulated series.
    """
    out: Dict[str, Dict[str, float]] = {}
    if len(spike_idx) < 3:
        return out
    sp = sorted(int(s) for s in spike_idx if int(s) < n_ticks)
    names = [f"{lo}-{hi if hi < 10 ** 9 else 'plus'}" for lo, hi in buckets]
    tallies = {nm: {"n": 0, **{f"h{h}": 0 for h in horizons}} for nm in names}
    for a, b in zip(sp, sp[1:]):
        g = b - a
        if g <= 0:
            continue
        for nm, (lo, hi) in zip(names, buckets):
            top = min(hi, g)
            if top <= lo:
                continue
            tallies[nm]["n"] += top - lo
            for h in horizons:
                start = max(lo, g - h)
                if top > start:
                    tallies[nm][f"h{h}"] += top - start
    for nm in names:
        t = tallies[nm]
        n = t["n"]
        out[nm] = {"n": n, **{f"p_{h}": (t[f"h{h}"] / n if n else float("nan"))
                              for h in horizons}}
    return out


def _simulate_memoryless(n_gaps: int, mean_gap: float, rng: random.Random) -> List[int]:
    """Spike positions from a clock with no memory at all: geometric gaps."""
    idx: List[int] = []
    pos = 0
    for _ in range(n_gaps + 1):
        idx.append(pos)
        pos += max(1, int(rng.expovariate(1.0 / mean_gap)))
    return idx


def memory_test(spike_idx: Sequence[int], n_ticks: int, sims: int = 1000,
                seed: int = 7) -> dict:
    """
    The whole A2 verdict. "rising" only when every one of five conditions holds, because
    any single one of them fires by luck often enough to have produced the belief the
    gates already rest on.
    """
    gaps = spike_gaps(spike_idx)
    n_gaps = len(gaps)
    mean_gap = sum(gaps) / n_gaps if n_gaps else 0.0
    sd = (sum((g - mean_gap) ** 2 for g in gaps) / (n_gaps - 1)) ** 0.5 if n_gaps > 1 else 0.0
    cv = sd / mean_gap if mean_gap else float("nan")

    j_stat, z, p_nbu = hollander_proschan_nbu(gaps)
    haz = bucket_hazards(spike_idx, n_ticks)

    # Both halves must say the same thing. A rule that only shows up in one half of the
    # data is the thing this whole document is about.
    half = len(spike_idx) // 2
    h1 = bucket_hazards(spike_idx[:half], n_ticks)
    h2 = bucket_hazards(spike_idx[half:], n_ticks)

    def spread(d: Dict[str, Dict[str, float]]) -> Optional[float]:
        a, b = d.get("0-100"), d.get("400-plus")
        if not a or not b:
            return None
        pa, pb = a.get(f"p_{H_SHORT}"), b.get(f"p_{H_SHORT}")
        if pa is None or pb is None or pa != pa or pb != pb:
            return None
        return pb - pa                        # positive = older ages spike sooner

    gap_all, gap_h1, gap_h2 = spread(haz), spread(h1), spread(h2)

    # A memoryless band for each bucket, so the measured hazards are read against what
    # the same series length would produce with no memory at all.
    rng = random.Random(seed)
    band: Dict[str, Dict[str, List[float]]] = {}
    if n_gaps >= 10 and mean_gap > 0:
        draws: Dict[str, Dict[str, List[float]]] = {}
        for _ in range(sims):
            sim = _simulate_memoryless(n_gaps, mean_gap, rng)
            hz = bucket_hazards(sim, sim[-1] + 1)
            for name, vals in hz.items():
                for key, v in vals.items():
                    if key == "n" or v != v:
                        continue
                    draws.setdefault(name, {}).setdefault(key, []).append(v)
        for name, keys in draws.items():
            band[name] = {}
            for key, vs in keys.items():
                vs.sort()
                lo = vs[int(0.05 * (len(vs) - 1))]
                hi = vs[int(0.95 * (len(vs) - 1))]
                band[name][key] = [round(lo, 4), round(hi, 4)]

    conds = {
        "enough_gaps":   n_gaps >= 200,
        "cv_below_0.85": cv == cv and cv < 0.85,
        "nbu_p_below_1pct": p_nbu < 0.01,
        "halves_agree":  (gap_h1 is not None and gap_h2 is not None
                          and gap_h1 > 0 and gap_h2 > 0),
        "spread_10pts":  gap_all is not None and gap_all >= 0.10,
    }
    verdict = "rising" if all(conds.values()) else "none"

    return {
        "n_gaps": n_gaps, "mean_gap": round(mean_gap, 1), "cv": round(cv, 4) if cv == cv else None,
        "nbu_J": round(j_stat, 4), "nbu_z": round(z, 3), "nbu_p": round(p_nbu, 6),
        "hazard": haz, "hazard_first_half": h1, "hazard_second_half": h2,
        "memoryless_band": band,
        "spread_0to100_vs_400plus": round(gap_all, 4) if gap_all is not None else None,
        "conditions": conds, "verdict": verdict,
        "ttt": ttt_curve(gaps),
    }


# ─────────────────────────────────────────────────────────────────────────────
# A3  spike sizes, the leftover past a stop, and whether the grind pays
# ─────────────────────────────────────────────────────────────────────────────
def _pct(xs: Sequence[float], q: float) -> float:
    if not xs:
        return float("nan")
    s = sorted(xs)
    k = q * (len(s) - 1)
    lo = int(math.floor(k))
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def leftover_past_stop(sizes: Sequence[float], sims: int = 40_000,
                       seed: int = 13) -> Dict[str, float]:
    """
    How far past the stop a spike carries.

    Ruin theory (Gerber and Shiu 1998) says this does not depend on where the stop sits:
    the overshoot past a level has the size pattern of the stationary excess of a single
    spike, mean E[X^2] / (2 E[X]). For spikes that vary the usual way that is one whole
    average spike. So a SELL loses the stop PLUS about one spike wherever the stop is,
    and a target smaller than stop plus leftover loses more than it wins by construction.

    The p90 comes from sampling that same distribution: draw a spike in proportion to its
    size, then a uniform point inside it.
    """
    xs = [float(s) for s in sizes if s > 0]
    if len(xs) < 5:
        return {"mean": float("nan"), "p90": float("nan"), "n": len(xs)}
    mean = sum(xs) / len(xs)
    second = sum(x * x for x in xs) / len(xs)
    mean_left = second / (2.0 * mean)

    rng = random.Random(seed)
    total = sum(xs)
    cum: List[float] = []
    run = 0.0
    for x in xs:
        run += x
        cum.append(run)
    draws: List[float] = []
    for _ in range(sims):
        u = rng.random() * total
        k = bisect.bisect_left(cum, u)
        draws.append(rng.random() * xs[min(k, len(xs) - 1)])
    return {"mean": round(mean_left, 4), "p90": round(_pct(draws, 0.90), 4), "n": len(xs)}


def spike_report(prices: Sequence[float], spike_idx: Sequence[int],
                 spike_size: Sequence[float], grind_window: int = 500) -> dict:
    """
    Spike sizes, the leftover, and whether the grind between spikes pays for them.

    fairness = grind earned over 500 ticks divided by the average spike. Above 1 and
    SELLs start ahead before spread; below 1 and BUYs do; at 1 neither side does and the
    exit only decides how often the spread is paid.
    """
    sizes = [float(s) for s in spike_size]
    spikes = set(int(i) for i in spike_idx)

    # Grind is the drift with the spikes taken out, which is what a SELL actually earns.
    moves = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    grind_moves = [m for i, m in enumerate(moves) if (i + 1) not in spikes]
    per_tick = sum(grind_moves) / len(grind_moves) if grind_moves else 0.0
    grind_500 = -per_tick * grind_window          # a SELL earns when price falls

    mean_spike = sum(sizes) / len(sizes) if sizes else float("nan")
    left = leftover_past_stop(sizes)
    return {
        "n_spikes": len(sizes),
        "size_median": round(_pct(sizes, 0.5), 4),
        "size_mean": round(mean_spike, 4) if mean_spike == mean_spike else None,
        "size_p90": round(_pct(sizes, 0.90), 4),
        "leftover_mean": left["mean"], "leftover_p90": left["p90"],
        "grind_per_tick": round(per_tick, 6),
        "grind_per_500_ticks": round(grind_500, 4),
        "fairness": round(grind_500 / mean_spike, 4) if mean_spike and mean_spike == mean_spike else None,
    }


# ─────────────────────────────────────────────────────────────────────────────
# A4  replay: every rule on the same entries and the same ticks
# ─────────────────────────────────────────────────────────────────────────────
class Rule:
    """One candidate way to enter and exit. Units are price units throughout."""

    def __init__(self, name: str, stop_u: float, target_u: Optional[float],
                 clock_ticks: int, cushion_u: float = 0.0, lock_u: float = 0.0,
                 stall_ticks: int = 0, close_on_spike: bool = False,
                 trail_u: float = 0.0, max_age_after_spike: Optional[int] = None,
                 use_gates: bool = True, side_only: int = 0,
                 buy: Optional[dict] = None):
        self.name = name
        self.stop_u = stop_u
        self.target_u = target_u
        self.clock_ticks = clock_ticks
        self.cushion_u = cushion_u
        self.lock_u = lock_u
        self.stall_ticks = stall_ticks
        self.close_on_spike = close_on_spike
        self.trail_u = trail_u
        self.max_age_after_spike = max_age_after_spike
        self.use_gates = use_gates
        # side_only: -1 = SELL entries only, +1 = BUY entries only, 0 = both.
        # buy: the BUY side's own plan when a rule takes both sides, because today's
        # plan is not the same on the two sides (BUY stop 0.45 of target, 11-minute
        # clock, close on the spike). Keys override the fields above for BUY entries.
        self.side_only = side_only
        self.buy = buy or {}

    def for_side(self, side: int) -> "Rule":
        if side < 0 or not self.buy:
            return self
        r = Rule.__new__(Rule)
        r.__dict__.update(self.__dict__)
        r.buy = {}
        for k, v in self.buy.items():
            setattr(r, k, v)
        return r


def simulate(prices: Sequence[float], spike_at: Sequence[bool], times: Sequence[int],
             i0: int, side: int, rule: Rule,
             spread: float = ROUND_TRIP_SPREAD) -> Optional[dict]:
    """
    Walk the recorded ticks forward from one entry under one rule.

    side is +1 for a BUY and -1 for a SELL. Profit is in price units with the round-trip
    spread charged once. When a spike crosses the stop the fill is taken at the price
    AFTER the spike, not at the stop - that overshoot is the whole point of A3 and
    pretending the stop holds is what makes a losing plan look break-even.
    """
    n = len(prices)
    if i0 + 2 >= n:
        return None
    rule = rule.for_side(side)
    entry = prices[i0]
    stop = entry - side * rule.stop_u
    target = entry + side * rule.target_u if rule.target_u else None
    best = entry
    best_i = i0
    locked = False
    t0 = times[i0]

    end = min(n - 1, i0 + rule.clock_ticks + 1)
    i = i0 + 1
    while i <= end:
        px = prices[i]
        fav = side * (px - entry)
        if side * (px - best) > 0:
            best, best_i = px, i

        # A spike through the stop fills past it, by however much the spike carried.
        crossed = (px <= stop) if side > 0 else (px >= stop)
        if crossed:
            return {"pnl": side * (px - entry) - spread, "ticks": i - i0,
                    "secs": times[i] - t0, "why": "stop"}

        if target is not None and (px >= target if side > 0 else px <= target):
            return {"pnl": side * (target - entry) - spread, "ticks": i - i0,
                    "secs": times[i] - t0, "why": "target"}

        if rule.close_on_spike and side > 0 and spike_at[i]:
            return {"pnl": fav - spread, "ticks": i - i0,
                    "secs": times[i] - t0, "why": "spike"}

        # Cushion lock: once the trade is a spike clear of entry, bank that much.
        if rule.cushion_u and not locked and fav >= rule.cushion_u:
            locked = True
            stop = entry + side * rule.lock_u
        if locked and rule.trail_u:
            trail = best - side * rule.trail_u
            if side * (trail - stop) > 0:
                stop = trail

        # Stall: a SELL that has stopped making new lows has stopped earning, and every
        # tick it stays open is another chance for a spike to take it.
        if rule.stall_ticks and side < 0 and (i - best_i) >= rule.stall_ticks:
            return {"pnl": fav - spread, "ticks": i - i0,
                    "secs": times[i] - t0, "why": "stall"}
        i += 1

    j = min(i, n - 1)
    return {"pnl": side * (prices[j] - entry) - spread, "ticks": j - i0,
            "secs": times[j] - t0, "why": "clock"}


def ages_since_spike(spike_idx: Sequence[int], n: int) -> List[int]:
    """Ticks since the last spike at every position; a big number before the first."""
    out = [10 ** 9] * n
    sp = sorted(int(s) for s in spike_idx)
    k = -1
    for t in range(n):
        while k + 1 < len(sp) and sp[k + 1] <= t:
            k += 1
        if k >= 0:
            out[t] = t - sp[k]
    return out


def entry_gates(age: int, side: int, avg_gap: float = 489.0) -> bool:
    """
    Today's overdue gates, exactly as timi-trader applies them.

    A SELL is refused once the spike looks overdue, a BUY is required to be. Both rest on
    the clock having memory. When A2 says it does not, these throw away about half the
    SELL signals and wave BUYs through for no reason, which is what R1 measures.
    """
    overdue = age / avg_gap if avg_gap else 0.0
    if side < 0:
        return overdue < 0.70
    return overdue >= 0.55


def build_rules(stats: dict, memory_verdict: str, spread: float) -> List[Rule]:
    """
    The candidate rules from the brief, with every level taken from measurement.

    Each rule says which side it is for. The SELL-only rules (R2 to R5) never see a BUY
    entry and the BUY-only rules (R6) never see a SELL, so a SELL rule is not credited or
    blamed for BUY trades it was never designed for.
    """
    med = stats.get("size_median") or 10.0
    mean_spike = stats.get("size_mean") or med
    left = stats.get("leftover_mean") or mean_spike
    grind_tick = abs(stats.get("grind_per_tick") or 0.0)

    sell_stop = 0.6 * med                       # today's SELL stop: 0.6 of the target
    sell_tp = med                               # target pulled to the measured jump
    buy_stop = 0.45 * med                       # today's BUY stop: 0.45 of the target
    # Today's BUY: TIMI's stop and target, an 11-minute clock (70% spike budget), and the
    # exit manager closes it on the spike in its favour. No stall rule, no cushion lock.
    today_buy = {"stop_u": buy_stop, "target_u": med, "clock_ticks": 660,
                 "cushion_u": 0.0, "lock_u": 0.0, "trail_u": 0.0, "stall_ticks": 0,
                 "close_on_spike": True}
    # Today's SELL lock: at C1 (one median spike of profit) the stop goes to entry plus
    # the cost, so noise cannot turn the trade into a loss. Not half a spike.
    lock = spread

    rules = [
        Rule("R0 today's plan", sell_stop, sell_tp, clock_ticks=H_LONG,
             cushion_u=med, lock_u=lock, stall_ticks=180, close_on_spike=True,
             use_gates=True, side_only=0, buy=today_buy),
        Rule("R1 no overdue gates", sell_stop, sell_tp, clock_ticks=H_LONG,
             cushion_u=med, lock_u=lock, stall_ticks=180, close_on_spike=True,
             use_gates=False, side_only=0, buy=today_buy),
    ]
    if memory_verdict == "rising":
        rules.append(Rule("R2 SELL within 60 ticks of a spike", sell_stop, sell_tp,
                          clock_ticks=H_LONG, cushion_u=med, lock_u=lock,
                          stall_ticks=180, close_on_spike=True, use_gates=False,
                          max_age_after_spike=60, side_only=-1))
    rules += [
        # The target the overshoot maths says a SELL needs before its wins can exceed
        # its losses: the stop it risks plus the spike that carries past it, plus costs.
        Rule("R3 SELL target = stop + leftover + spread", sell_stop,
             sell_stop + left + spread, clock_ticks=H_LONG, cushion_u=med,
             lock_u=lock, stall_ticks=180, close_on_spike=True, use_gates=False,
             side_only=-1),
        # De Finetti's barrier: bank at one level and start again, rather than letting a
        # winner ride through more spikes.
        Rule("R4 SELL fixed take profit at median spike", sell_stop, med + spread,
             clock_ticks=H_LONG, cushion_u=0.0, lock_u=0.0, stall_ticks=180,
             close_on_spike=True, use_gates=False, side_only=-1),
        Rule("R5 SELL trail after cushion, target kept", sell_stop, sell_tp,
             clock_ticks=H_LONG, cushion_u=med, lock_u=lock, trail_u=med,
             stall_ticks=180, close_on_spike=True, use_gates=False, side_only=-1),
    ]
    # A BUY's stop is really a budget for how long it can wait for the spike.
    for mins in (5, 10, 15):
        wait_ticks = int(mins * 60)
        stop = max(buy_stop, grind_tick * wait_ticks)
        rules.append(Rule(f"R6 BUY close on spike, {mins}min wait", stop, None,
                          clock_ticks=max(H_LONG, wait_ticks), close_on_spike=True,
                          use_gates=False, side_only=1))
    return rules


def _agg(rows: List[dict]) -> dict:
    if not rows:
        return {"trades": 0}
    pnls = [r["pnl"] for r in rows]
    hours = sum(r["secs"] for r in rows) / 3600.0
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    return {
        "trades": len(rows),
        "per_hour": round(sum(pnls) / hours, 4) if hours > 0 else None,
        "per_trade": round(sum(pnls) / len(pnls), 4),
        "win_rate": round(len(wins) / len(pnls), 4),
        "avg_win": round(sum(wins) / len(wins), 4) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 4) if losses else 0.0,
        "worst_loss": round(min(pnls), 4),
        "trades_per_hour": round(len(rows) / hours, 3) if hours > 0 else None,
    }


def replay(prices: Sequence[float], times: Sequence[int], spike_idx: Sequence[int],
           entries: List[Tuple[int, int, bool]], rules: List[Rule],
           spread: float = ROUND_TRIP_SPREAD, reshuffles: int = 500,
           seed: int = 19) -> dict:
    """
    Every rule on the same entries and the same ticks - common random numbers, which is
    what makes the comparison between rules mean anything (Glasserman and Yao 1992).
    Comparing rules across different nights is what produced the run of changes the brief
    is reacting to.

    entries is (tick index, side, is_real). A rule is approved only when TIMI's own
    entries beat coin-flip entries by more than reshuffling the labels produces, in both
    halves of the data.
    """
    n = len(prices)
    spike_at = [False] * n
    for s in spike_idx:
        if 0 <= s < n:
            spike_at[s] = True
    ages = ages_since_spike(spike_idx, n)
    half = n // 2

    out: Dict[str, dict] = {}
    rng = random.Random(seed)

    for rule in rules:
        real: List[dict] = []
        flip: List[dict] = []
        halves: Dict[int, Dict[str, List[dict]]] = {0: {"r": [], "f": []},
                                                    1: {"r": [], "f": []}}
        tagged: List[Tuple[dict, bool, int]] = []
        for i0, side, is_real in entries:
            if i0 <= 0 or i0 >= n - 2:
                continue
            # A rule only takes the side it was built for.
            if rule.side_only and side != rule.side_only:
                continue
            age = ages[i0]
            if rule.use_gates and not entry_gates(age, side):
                continue
            if rule.max_age_after_spike is not None and side < 0 and age > rule.max_age_after_spike:
                continue
            res = simulate(prices, spike_at, times, i0, side, rule, spread)
            if res is None:
                continue
            tagged.append((res, is_real, 0 if i0 < half else 1))
            (real if is_real else flip).append(res)
            halves[0 if i0 < half else 1]["r" if is_real else "f"].append(res)

        a_real, a_flip = _agg(real), _agg(flip)
        edge = None
        if a_real.get("per_hour") is not None and a_flip.get("per_hour") is not None:
            edge = a_real["per_hour"] - a_flip["per_hour"]

        # Luck band: keep the same trades, reshuffle which of them were "real".
        band = None
        if edge is not None and len(tagged) >= 20:
            n_real = sum(1 for _, r, _ in tagged if r)
            diffs: List[float] = []
            idxs = list(range(len(tagged)))
            for _ in range(reshuffles):
                rng.shuffle(idxs)
                rr = [tagged[k][0] for k in idxs[:n_real]]
                ff = [tagged[k][0] for k in idxs[n_real:]]
                ar, af = _agg(rr), _agg(ff)
                if ar.get("per_hour") is not None and af.get("per_hour") is not None:
                    diffs.append(ar["per_hour"] - af["per_hour"])
            if diffs:
                diffs.sort()
                band = [round(diffs[int(0.05 * (len(diffs) - 1))], 4),
                        round(diffs[int(0.95 * (len(diffs) - 1))], 4)]

        half_edges = []
        for h in (0, 1):
            hr, hf = _agg(halves[h]["r"]), _agg(halves[h]["f"])
            half_edges.append(hr.get("per_hour", None) is not None
                              and hf.get("per_hour", None) is not None
                              and hr["per_hour"] > hf["per_hour"])

        approved = bool(edge is not None and band is not None
                        and edge > band[1] and all(half_edges))
        out[rule.name] = {"real": a_real, "coin_flip": a_flip,
                          "edge_per_hour": round(edge, 4) if edge is not None else None,
                          "luck_band": band, "halves_agree": half_edges,
                          "approved": approved}

    ranked = sorted((k for k, v in out.items() if v["approved"]),
                    key=lambda k: -(out[k]["real"]["per_hour"] or -9e9))
    return {"rules": out, "approved_ranked": ranked}


# ─────────────────────────────────────────────────────────────────────────────
# A5  what the gap between signal and fill costs
# ─────────────────────────────────────────────────────────────────────────────
def fill_delay_report(rows: Sequence[dict]) -> dict:
    """
    Perold's implementation shortfall: the gap between the price the decision was made
    at and the price actually traded. The overdue figure is read at the scan, but the
    trade opens when the EA picks the signal up - a spike in between turns a fresh-cycle
    SELL into an old-cycle one. Worth a new EA file only if it costs more than a tenth of
    the target.
    """
    secs: List[float] = []
    shortfall: List[float] = []
    spiked = 0
    counted = 0
    for r in rows:
        try:
            s = r.get("signal_to_fill_secs")
            if s is not None and float(s) >= 0:
                secs.append(float(s))
            req, fill = r.get("requested_price"), r.get("fill_price")
            stop, side = r.get("stop_price"), str(r.get("side", "")).upper()
            if req and fill and stop:
                req, fill, stop = float(req), float(fill), float(stop)
                tgt = abs(float(r.get("target_price") or 0) - fill) or abs(fill - stop)
                if tgt > 0:
                    sgn = 1.0 if side == "BUY" else -1.0
                    shortfall.append(sgn * (fill - req) / tgt)
                    counted += 1
            # A spike between scan and fill shows up as a fill far from the request.
            if req and fill and abs(float(fill) - float(req)) > 2.0:
                spiked += 1
        except (TypeError, ValueError):
            continue
    return {
        "n": len(rows),
        "signal_to_fill_secs_mean": round(sum(secs) / len(secs), 3) if secs else None,
        "signal_to_fill_secs_p90": round(_pct(secs, 0.9), 3) if secs else None,
        "shortfall_share_of_target_mean": round(sum(shortfall) / len(shortfall), 4) if shortfall else None,
        "shortfall_measured_on": counted,
        "share_with_spike_between": round(spiked / len(rows), 4) if rows else None,
        "worth_an_ea_change": bool(shortfall and abs(sum(shortfall) / len(shortfall)) > 0.10),
    }


# ─────────────────────────────────────────────────────────────────────────────
# A6  write the answers where the server can read them
# ─────────────────────────────────────────────────────────────────────────────
def _rest(path: str, method: str = "GET", body: Optional[list] = None) -> object:
    import urllib.request

    base = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not base or not key:
        raise SystemExit("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{base}/rest/v1/{path}", data=data, method=method,
                                 headers={"apikey": key, "Authorization": f"Bearer {key}",
                                          "Content-Type": "application/json",
                                          "Prefer": "resolution=merge-duplicates"})
    with urllib.request.urlopen(req) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else None


def _load_rows(table: str, symbol: Optional[str], limit: int) -> List[dict]:
    """
    Read a log table without assuming which time column it has. Tries the likely ones in
    turn and says out loud when none works, because an empty read here leaves the replay
    with no real entries and every rule silently unapproved.
    """
    where = f"&symbol=eq.{symbol.replace(' ', '%20')}" if symbol else ""
    last = None
    for order in ("created_at", "opened_at", "closed_at", ""):
        q = f"{table}?select=*{where}&limit={limit}" + (f"&order={order}.desc" if order else "")
        try:
            return _rest(q) or []
        except (Exception, SystemExit) as exc:          # no keys set is not a crash here
            last = exc
            continue
    print(f"  WARNING: could not read {table} ({last})")
    return []


def load_conditions(symbol: str = "Boom 500 Index", limit: int = 5000) -> List[dict]:
    return _load_rows("trade_conditions", symbol, limit)


def write_tables(symbol: str, mem: dict, stats: dict, plan_rows: List[dict]) -> None:
    rows = []
    for bucket, vals in (mem.get("hazard") or {}).items():
        rows.append({"symbol": symbol, "age_bucket": bucket,
                     "p_spike_180": vals.get(f"p_{H_SHORT}"),
                     "p_spike_498": vals.get(f"p_{H_LONG}"),
                     "n_gaps": mem.get("n_gaps"), "cv": mem.get("cv"),
                     "nbu_p": mem.get("nbu_p"), "verdict": mem.get("verdict"),
                     # Carried here so the server reads the measured spike size and
                     # overshoot rather than having them pasted in by hand.
                     "mean_spike": stats.get("size_mean"),
                     "leftover_mean": stats.get("leftover_mean")})
    if rows:
        _rest("spike_hazard?on_conflict=symbol,age_bucket", "POST", rows)
        print(f"  wrote {len(rows)} spike_hazard rows")
    if plan_rows:
        _rest("boom_plan_table?on_conflict=symbol,side,stop_spikes,target_spikes",
              "POST", plan_rows)
        print(f"  wrote {len(plan_rows)} boom_plan_table rows")


def plan_table(prices: Sequence[float], times: Sequence[int], spike_idx: Sequence[int],
               stats: dict, symbol: str, spread: float,
               grid: Sequence[float] = (0.3, 0.5, 0.75, 1.0, 1.5),
               samples: int = 400, seed: int = 23) -> List[dict]:
    """
    Win chance, average win, average loss and average minutes for each stop and target,
    measured on the real ticks and expressed in average spikes.

    This replaces target / (target + stop) for Boom and Crash. That formula is for a price
    that walks without jumping: it treats every loss as the size of the stop, so a SELL
    whose real losses are 1.3 spikes reads as a winning bet at 62% when it only breaks
    even at 72%.
    """
    mean_spike = stats.get("size_mean") or 1.0
    n = len(prices)
    spike_at = [False] * n
    for s in spike_idx:
        if 0 <= s < n:
            spike_at[s] = True
    rng = random.Random(seed)
    starts = [rng.randrange(SPIKE_WINDOW, max(SPIKE_WINDOW + 1, n - H_LONG - 2))
              for _ in range(samples)]

    out: List[dict] = []
    for side_name, side in (("SELL", -1), ("BUY", 1)):
        for st in grid:
            for tg in grid:
                rule = Rule("grid", st * mean_spike, tg * mean_spike,
                            clock_ticks=H_LONG, close_on_spike=(side > 0))
                res = [simulate(prices, spike_at, times, i0, side, rule, spread)
                       for i0 in starts]
                res = [r for r in res if r]
                if len(res) < 30:
                    continue
                a = _agg(res)
                # Stored in AVERAGE SPIKES, the same unit the table is keyed on and the
                # server converts the plan into. The spread is already charged inside
                # simulate(), so these are after-spread figures: the server must not
                # take the spread off again. avg_loss is negative.
                out.append({"symbol": symbol, "side": side_name,
                            "stop_spikes": st, "target_spikes": tg,
                            "win_chance": a["win_rate"],
                            "avg_win": round(a["avg_win"] / mean_spike, 4),
                            "avg_loss": round(a["avg_loss"] / mean_spike, 4),
                            "avg_minutes": round(sum(r["secs"] for r in res) / len(res) / 60.0, 3)})
    return out


# ─────────────────────────────────────────────────────────────────────────────
# entries for the replay
# ─────────────────────────────────────────────────────────────────────────────
def _entry_epoch(r: dict) -> Optional[int]:
    """
    When a logged trade opened. The condition log has no fixed opened_at column: the
    open time is the row's created_at (cond_entry writes the row when the trade opens),
    or opened_at if the EA sent one, or closed_at minus minutes_open for a shadow trade,
    which is written at its close.
    """
    import datetime as dt

    def ep(v) -> Optional[int]:
        if not v:
            return None
        try:
            return int(dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp())
        except Exception:
            return None

    extra = r.get("extra") if isinstance(r.get("extra"), dict) else {}
    for k in ("opened_at", "open_time"):
        e = ep(r.get(k) or extra.get(k))
        if e:
            return e
    if r.get("closed_at") and r.get("minutes_open") is not None:
        c = ep(r.get("closed_at"))
        try:
            if c:
                return c - int(float(r["minutes_open"]) * 60)
        except (TypeError, ValueError):
            pass
    return ep(r.get("created_at"))


def build_entries(times: Sequence[int], conditions: Sequence[dict],
                  shadows: Sequence[dict], coin_flips: int = 2000,
                  seed: int = 29) -> List[Tuple[int, int, bool]]:
    """
    TIMI's real entries placed on the tick series by their open time, against a baseline
    of chance entries: the shadow trades (TIMI's own random-time virtual trades) plus
    coin-flip entries at random times.

    Shadow trades go in the BASELINE, not with the real entries. They are written at
    random to be the chance comparison every real result is measured against, so
    counting them as TIMI's entries would dilute the very edge being tested.
    """
    out: List[Tuple[int, int, bool]] = []
    if not times:
        return out
    t0, t1 = times[0], times[-1]

    def place(r: dict) -> Optional[int]:
        ep = _entry_epoch(r)
        if ep is None or ep < t0 or ep > t1:
            return None
        k = bisect.bisect_left(times, ep)
        return k if 0 < k < len(times) - 2 else None

    for src, is_real in ((conditions, True), (shadows, False)):
        for r in src:
            i = place(r)
            if i is None:
                continue
            side = 1 if str(r.get("side", "")).upper() == "BUY" else -1
            out.append((i, side, is_real))

    rng = random.Random(seed)
    lo, hi = SPIKE_WINDOW + 1, max(SPIKE_WINDOW + 2, len(times) - H_LONG - 2)
    for _ in range(coin_flips):
        out.append((rng.randrange(lo, hi), 1 if rng.random() < 0.5 else -1, False))
    return out


# ─────────────────────────────────────────────────────────────────────────────
# report
# ─────────────────────────────────────────────────────────────────────────────
def plain_report(mem: dict, stats: dict, rep: Optional[dict], fill: Optional[dict]) -> str:
    L: List[str] = []
    A = L.append
    A("")
    A("=" * 74)
    A("DOES THE SPIKE CLOCK HAVE MEMORY?")
    A("=" * 74)
    A(f"  {mem['n_gaps']} spike gaps, average {mem['mean_gap']:.0f} ticks apart.")
    cv = mem.get("cv")
    A(f"  Spread of the gaps against their average: {cv}.  "
      f"(1.0 means no memory at all.)")
    A(f"  New-better-than-used test: p = {mem['nbu_p']:.2e}  "
      f"(small means the spike really does get more likely as it ages.)")
    hz = mem.get("hazard") or {}
    if hz:
        A("")
        A("  Chance a spike arrives soon, by how long since the last one:")
        A(f"    {'entered':<14}{'3 min':>10}{'8.3 min':>10}   {'no-memory band (3 min)':>26}")
        for name in ("0-100", "100-250", "250-400", "400-plus"):
            v = hz.get(name)
            if not v:
                continue
            band = ((mem.get("memoryless_band") or {}).get(name) or {}).get(f"p_{H_SHORT}")
            bs = f"{band[0]:.0%} to {band[1]:.0%}" if band else "n/a"
            p1, p2 = v.get(f"p_{H_SHORT}"), v.get(f"p_{H_LONG}")
            A(f"    {name + ' ticks':<14}{p1:>9.0%}{p2:>10.0%}   {bs:>26}")
    A("")
    for k, ok in mem["conditions"].items():
        A(f"    {'yes' if ok else 'no ':<4} {k}")
    A("")
    if mem["verdict"] == "rising":
        A("  VERDICT: memory is real. SELL as soon after a spike as possible and keep")
        A("  BUYs for late in the cycle, using the measured chances above.")
    else:
        A("  VERDICT: not shown. The overdue gates should go to log-only - as they are")
        A("  they throw away about half the SELL signals and pass BUYs for no reason.")

    A("")
    A("=" * 74)
    A("HOW BIG IS THE LEFTOVER PAST A STOP, AND DOES THE GRIND PAY?")
    A("=" * 74)
    A(f"  {stats['n_spikes']} spikes.  median {stats['size_median']}, "
      f"average {stats['size_mean']}, 90th percentile {stats['size_p90']} price units.")
    A(f"  A spike that crosses a stop carries about {stats['leftover_mean']} price units")
    A(f"  PAST it on average, {stats['leftover_p90']} at the 90th percentile - and that")
    A("  does not change wherever the stop sits. So a SELL risks its stop plus that.")
    A(f"  Grind over 500 ticks: {stats['grind_per_500_ticks']} price units.")
    f_ = stats.get("fairness")
    if f_ is not None:
        A(f"  Fairness (grind over 500 ticks / average spike): {f_}")
        if f_ > 1.1:
            A("  The grind pays more than the spikes take: SELLs start ahead, before spread.")
        elif f_ < 0.9:
            A("  The spikes take more than the grind pays: BUYs start ahead, before spread.")
        else:
            A("  Neither side starts ahead. The exit only decides how often spread is paid.")

    if rep:
        A("")
        A("=" * 74)
        A("EVERY RULE ON THE SAME ENTRIES AND THE SAME TICKS")
        A("=" * 74)
        A("  Profit per hour in a trade, in price units, after spread. 'flip' is the")
        A("  baseline: shadow trades plus coin-flip entries under the same rule.")
        A(f"  {'rule':<46}{'real/hr':>9}{'flip/hr':>9}{'edge':>8}  ok")
        for name, v in rep["rules"].items():
            r = v["real"].get("per_hour")
            f2 = v["coin_flip"].get("per_hour")
            e = v["edge_per_hour"]
            A(f"  {name:<46}{(f'{r:.3f}' if r is not None else 'n/a'):>9}"
              f"{(f'{f2:.3f}' if f2 is not None else 'n/a'):>9}"
              f"{(f'{e:+.3f}' if e is not None else 'n/a'):>8}"
              f"  {'YES' if v['approved'] else 'no'}")
        A("")
        if rep["approved_ranked"]:
            A(f"  Best approved rule: {rep['approved_ranked'][0]}")
        else:
            A("  No rule beat coin-flip entries by more than luck. Change nothing yet;")
            A("  record more ticks and more trades, then run this again.")

    if fill and not fill.get("n"):
        A("")
        A("  Signal-to-fill check skipped: no condition-log rows were read.")
    if fill and fill.get("n"):
        A("")
        A("=" * 74)
        A("WHAT THE GAP BETWEEN SIGNAL AND FILL COSTS")
        A("=" * 74)
        A(f"  {fill['n']} trades.  signal to fill: {fill['signal_to_fill_secs_mean']}s "
          f"average, {fill['signal_to_fill_secs_p90']}s at the 90th percentile.")
        A(f"  Fill against the price asked for, as a share of the target: "
          f"{fill['shortfall_share_of_target_mean']}")
        if fill["worth_an_ea_change"]:
            A("  That is more than a tenth of the target. Reading the spike age again at")
            A("  fill time is worth a new EA file.")
        else:
            A("  Under a tenth of the target. No EA change needed for this.")
    A("")
    return "\n".join(L)


def longest_stretch(times: List[int], prices: List[float], max_hole_secs: int = 30
                    ) -> Tuple[List[int], List[float]]:
    """
    Keep the longest run of ticks with no hole in it. A hole left between two recording
    sessions would otherwise read as one very long spike gap and a very old spike age,
    which is exactly the reading that makes a clock look like it has memory.
    """
    if len(times) < 2:
        return times, prices
    best = (0, 0)
    start = 0
    holes = 0
    for k in range(1, len(times) + 1):
        if k == len(times) or times[k] - times[k - 1] > max_hole_secs:
            if k < len(times):
                holes += 1
            if k - start > best[1] - best[0]:
                best = (start, k)
            start = k
    if holes:
        a, b = best
        print(f"  {holes} hole(s) in the recording; using the longest unbroken stretch, "
              f"{b - a} ticks ({(times[b - 1] - times[a]) / 3600:.1f} hours)")
        return times[a:b], prices[a:b]
    return times, prices


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbol", default="BOOM500")
    p.add_argument("--mt5-symbol", default="Boom 500 Index")
    p.add_argument("--ticks", type=int, default=150_000, help="how many ticks to fetch")
    p.add_argument("--fetch", action="store_true", help="fetch ticks from Deriv first")
    p.add_argument("--append", action="store_true", help="keep recording forward")
    p.add_argument("--csv", default=TICKS_CSV, help="read ticks from here instead")
    p.add_argument("--coin-flips", type=int, default=2000)
    p.add_argument("--reshuffles", type=int, default=500)
    p.add_argument("--sims", type=int, default=1000, help="no-memory series for the band")
    p.add_argument("--spread", type=float, default=ROUND_TRIP_SPREAD)
    p.add_argument("--no-replay", action="store_true")
    p.add_argument("--write", action="store_true", help="write spike_hazard and boom_plan_table")
    p.add_argument("--json", default="", help="also write the full result here")
    a = p.parse_args(argv)

    if a.fetch or a.append:
        times, prices = fetch_ticks(a.symbol, a.ticks, append=a.append)
    else:
        if not os.path.exists(a.csv):
            print(f"No ticks at {a.csv}. Run with --fetch first.")
            return 2
        times, prices = load_ticks(a.csv)
    print(f"  {len(prices)} ticks, {(times[-1] - times[0]) / 3600:.1f} hours")
    times, prices = longest_stretch(times, prices)

    idx, size = find_spikes(prices)
    print(f"  {len(idx)} spikes found")
    mem = memory_test(idx, len(prices), sims=a.sims)
    stats = spike_report(prices, idx, size)

    rep = None
    fill = None
    if not a.no_replay:
        conds = load_conditions(a.mt5_symbol)
        shadows = []
        try:
            shadows = _load_rows("shadow_trades", a.mt5_symbol, 2000)
        except Exception:
            pass
        fill = fill_delay_report(conds)
        entries = build_entries(times, conds, shadows, a.coin_flips)
        n_real = sum(1 for e in entries if e[2])
        print(f"  {n_real} real entries, {sum(1 for e in entries if not e[2])} "
              f"baseline entries (shadow trades + coin flips)")
        if n_real == 0:
            print("  WARNING: no logged trade falls inside the recorded ticks. Every rule")
            print("  will show 'no'. Record ticks that cover your recent trades (--append")
            print("  daily), or check trade_conditions has rows for this symbol.")
        rules = build_rules(stats, mem["verdict"], a.spread)
        rep = replay(prices, times, idx, entries, rules, a.spread, a.reshuffles)

    print(plain_report(mem, stats, rep, fill))

    if a.write:
        rows = plan_table(prices, times, idx, stats, a.mt5_symbol, a.spread)
        # Written under the Deriv code (BOOM500), which is what the entry gates look up.
        # The server also matches "Boom 500 Index" to it, so either name works.
        write_tables(a.symbol, mem, stats,
                     [dict(r, symbol=a.symbol) for r in rows])
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({"memory": mem, "spikes": stats, "replay": rep, "fill": fill},
                      fh, indent=2, default=str)
        print(f"  full result written to {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

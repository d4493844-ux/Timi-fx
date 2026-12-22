"""
Tests for boom_entry_exit.

The three the brief names, first: a memoryless series must come back "none", a
Weibull-1.7 series must come back "rising", and exponential spikes must give a leftover
of about one mean spike. A test that only checks the code runs would pass just as well
on a detector that always answers "none", so each of these is a case where the answer is
known in advance and wrong answers are distinguishable.
"""
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import importlib.util

_spec = importlib.util.spec_from_file_location(
    "bee", os.path.join(os.path.dirname(os.path.abspath(__file__)), "boom_entry_exit.py"))
bee = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bee)

PASS = 0
FAIL = 0


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  FAIL  {label}  {extra}")


def near(label, got, want, tol):
    check(label, abs(got - want) <= tol, f"got {got:.4f}, wanted {want:.4f} +- {tol}")


# ── synthetic series ────────────────────────────────────────────────────────
def make_series(gaps, spike_sizes, grind_sd=0.05, grind_drift=-0.01, seed=5):
    """A grind that drifts down, plus up-spikes at the given gaps. Boom 500 in miniature."""
    rng = random.Random(seed)
    prices = [6400.0]
    truth = []
    for gap, size in zip(gaps, spike_sizes):
        for _ in range(max(1, int(gap)) - 1):
            prices.append(prices[-1] + grind_drift + rng.gauss(0, grind_sd))
        truth.append(len(prices))
        prices.append(prices[-1] + size)
    times = list(range(1_700_000_000, 1_700_000_000 + len(prices)))
    return times, prices, truth


def exp_gaps(n, mean, seed):
    r = random.Random(seed)
    return [max(30, r.expovariate(1.0 / mean)) for _ in range(n)]


def weibull_gaps(n, mean, k, seed):
    r = random.Random(seed)
    lam = mean / math.gamma(1 + 1 / k)
    return [max(30, lam * (-math.log(r.random())) ** (1 / k)) for _ in range(n)]


def exp_sizes(n, mean, seed):
    r = random.Random(seed)
    return [max(1.0, r.expovariate(1.0 / mean)) for _ in range(n)]


# ── 1. spike detection finds the planted spikes ─────────────────────────────
g = exp_gaps(250, 489, 1)
s = exp_sizes(250, 15, 2)
times, prices, truth = make_series(g, s)
idx, size = bee.find_spikes(prices)
found = set(idx)
hit = sum(1 for t in truth if t in found or t + 1 in found or t - 1 in found)
check("most planted spikes are found", hit >= 0.85 * len(truth), f"{hit}/{len(truth)}")
check("not many extra spikes invented", len(idx) <= 1.25 * len(truth), f"{len(idx)} vs {len(truth)}")

# ── 2. THE TEST: a memoryless series must say "none" ────────────────────────
mem = bee.memory_test(idx, len(prices), sims=120, seed=3)
check("memoryless series -> verdict none", mem["verdict"] == "none",
      f"verdict={mem['verdict']} cv={mem['cv']} nbu_p={mem['nbu_p']}")
check("...and its cv sits near 1.0", 0.8 <= (mem["cv"] or 0) <= 1.25, f"cv={mem['cv']}")
check("...and the NBU test does not fire", mem["nbu_p"] > 0.01, f"p={mem['nbu_p']}")

# ── 3. THE TEST: Weibull shape 1.7 must say "rising" ────────────────────────
gw = weibull_gaps(400, 489, 1.7, 11)
sw = exp_sizes(400, 15, 12)
tw, pw, truth_w = make_series(gw, sw, seed=9)
iw, _ = bee.find_spikes(pw)
memw = bee.memory_test(iw, len(pw), sims=120, seed=3)
check("Weibull 1.7 series -> verdict rising", memw["verdict"] == "rising",
      f"verdict={memw['verdict']} conditions={memw['conditions']}")
check("...cv below 0.85", (memw["cv"] or 9) < 0.85, f"cv={memw['cv']}")
check("...NBU fires", memw["nbu_p"] < 0.01, f"p={memw['nbu_p']}")
hz = memw["hazard"]
if hz.get("0-100") and hz.get("400-plus"):
    check("...and a fresh entry really is safer than an old one",
          hz["400-plus"]["p_180"] - hz["0-100"]["p_180"] >= 0.10,
          f"{hz['0-100']['p_180']:.3f} vs {hz['400-plus']['p_180']:.3f}")

# ── 4. THE TEST: exponential spikes -> leftover is one mean spike ───────────
for mean_spike in (8.0, 15.0, 40.0):
    sizes = exp_sizes(6000, mean_spike, seed=int(mean_spike))
    left = bee.leftover_past_stop(sizes, sims=20_000)
    m = sum(sizes) / len(sizes)
    near(f"exponential spikes, mean {mean_spike:g}: leftover is one mean spike",
         left["mean"] / m, 1.0, 0.06)

# Spikes that are all much the same size leave much less behind - about half a spike.
same = [15.0 + random.Random(7).gauss(0, 0.4) for _ in range(6000)]
lf = bee.leftover_past_stop(same, sims=20_000)
near("near-constant spikes: leftover is about half a spike",
     lf["mean"] / (sum(same) / len(same)), 0.5, 0.08)

# ── 5. the leftover does not depend on where the stop sits ──────────────────
# This is the Gerber-Shiu claim the whole SELL argument rests on, so it is measured
# directly: simulate SELLs with different stops and read the overshoot each time.
sizes = exp_sizes(4000, 15.0, 31)
spike_at_truth = None
rng = random.Random(41)
for stop in (4.0, 10.0, 20.0):
    overs = []
    for _ in range(8000):
        sz = sizes[rng.randrange(len(sizes))]
        if sz > stop:
            overs.append(sz - stop)
    if overs:
        near(f"overshoot past a {stop:g}-unit stop is still about one mean spike",
             (sum(overs) / len(overs)) / 15.0, 1.0, 0.12)

# ── 6. the TTT curve separates the two ──────────────────────────────────────
t_exp = bee.ttt_curve(g)
t_wb = bee.ttt_curve(gw)


def area(curve):
    return sum(y for _, y in curve) / len(curve) if curve else 0.0


check("TTT: memoryless sits near the 45-degree line", abs(area(t_exp) - 0.5) < 0.06,
      f"area={area(t_exp):.3f}")
check("TTT: rising hazard bows above it", area(t_wb) > area(t_exp),
      f"{area(t_wb):.3f} vs {area(t_exp):.3f}")

# ── 7. the simulator fills past the stop, it does not hold at it ────────────
# A SELL with a 5-unit stop, and a 30-unit spike two ticks later. The fill must land
# about 30 units against, not 5: the overshoot is the thing being measured.
px = [6400.0, 6400.0, 6400.0 + 30.0, 6430.0, 6430.0]
sp = [False, False, True, False, False]
tm = list(range(1_700_000_000, 1_700_000_000 + len(px)))
r = bee.simulate(px, sp, tm, 1, -1, bee.Rule("t", stop_u=5.0, target_u=10.0, clock_ticks=50),
                 spread=0.0)
check("a spike through a SELL stop fills past it", r and r["pnl"] < -25,
      f"pnl={r['pnl'] if r else None}")
check("...and is recorded as a stop", r and r["why"] == "stop")

# A BUY that reaches its target fills at the target.
px2 = [6400.0, 6400.0, 6405.0, 6411.0]
r2 = bee.simulate(px2, [False] * 4, list(range(4)), 1, 1,
                  bee.Rule("t", stop_u=5.0, target_u=10.0, clock_ticks=50), spread=0.0)
near("a BUY target fills at the target", r2["pnl"], 10.0, 1e-9)

# ── 8. the gates behave as timi-trader applies them ─────────────────────────
check("a fresh SELL is allowed", bee.entry_gates(50, -1) is True)
check("an overdue SELL is refused", bee.entry_gates(400, -1) is False)
check("a fresh BUY is refused", bee.entry_gates(50, 1) is False)
check("an overdue BUY is allowed", bee.entry_gates(400, 1) is True)

# ── 9. ages since spike ─────────────────────────────────────────────────────
ages = bee.ages_since_spike([10, 25], 30)
check("age is 0 at the spike", ages[10] == 0 and ages[25] == 0)
check("age counts up after it", ages[15] == 5 and ages[29] == 4)
check("age before the first spike is unknown, not zero", ages[5] > 10 ** 8)

# ── 10. a replay with no edge approves nothing ──────────────────────────────
# Coin-flip entries labelled "real" at random: there is no entry edge to find, and a
# replay that approves a rule here would approve anything.
ents = []
rr = random.Random(77)
lo, hi = bee.SPIKE_WINDOW + 1, len(prices) - bee.H_LONG - 2
for k in range(1200):
    ents.append((rr.randrange(lo, hi), 1 if rr.random() < 0.5 else -1, k % 2 == 0))
rules = bee.build_rules(bee.spike_report(prices, idx, size), "none", 1.26)
out = bee.replay(prices, times, idx, ents, rules, 1.26, reshuffles=120, seed=5)
check("no entry edge -> nothing approved", len(out["approved_ranked"]) == 0,
      f"approved={out['approved_ranked']}")


# ── 11. fixes in v2 ─────────────────────────────────────────────────────────
# 11a. the per-gap hazard count gives exactly what walking every tick gives
def _tick_walk(spike_idx, n_ticks, horizons=(bee.H_SHORT, bee.H_LONG)):
    sp = sorted(spike_idx)
    names = [f"{lo}-{hi if hi < 10 ** 9 else 'plus'}" for lo, hi in bee.AGE_BUCKETS]
    tal = {nm: {"n": 0, **{h: 0 for h in horizons}} for nm in names}
    pos = 0
    for tt in range(sp[0], min(sp[-1], n_ticks)):
        while pos + 1 < len(sp) and sp[pos + 1] <= tt:
            pos += 1
        age, nxt = tt - sp[pos], sp[pos + 1]
        for nm, (lo, hi) in zip(names, bee.AGE_BUCKETS):
            if lo <= age < hi:
                tal[nm]["n"] += 1
                for h in horizons:
                    if nxt - tt <= h:
                        tal[nm][h] += 1
                break
    return {nm: {"n": v["n"], **{f"p_{h}": v[h] / v["n"] for h in horizons}}
            for nm, v in tal.items() if v["n"]}

fast = bee.bucket_hazards(iw, len(pw))
slow = _tick_walk(sorted(iw), len(pw))
for nm, v in slow.items():
    check(f"fast hazard count matches the tick walk ({nm})",
          fast[nm]["n"] == v["n"] and abs(fast[nm]["p_180"] - v["p_180"]) < 1e-12
          and abs(fast[nm]["p_498"] - v["p_498"]) < 1e-12, f"{fast[nm]} vs {v}")

# 11b. a SELL-only rule never takes a BUY entry, a BUY-only rule never takes a SELL
st = bee.spike_report(prices, idx, size)
rls = {r.name: r for r in bee.build_rules(st, "rising", 1.26)}
one_buy = [(bee.SPIKE_WINDOW + 50, 1, True), (bee.SPIKE_WINDOW + 90, 1, False)]
o = bee.replay(prices, times, idx, one_buy, list(rls.values()), 1.26, reshuffles=10)
for nm, v in o["rules"].items():
    if rls[nm].side_only == -1:
        check(f"{nm} sees no BUY entries", v["real"]["trades"] == 0 and v["coin_flip"]["trades"] == 0)
one_sell = [(bee.SPIKE_WINDOW + 50, -1, True), (bee.SPIKE_WINDOW + 90, -1, False)]
o = bee.replay(prices, times, idx, one_sell, list(rls.values()), 1.26, reshuffles=10)
for nm, v in o["rules"].items():
    if rls[nm].side_only == 1:
        check(f"{nm} sees no SELL entries", v["real"]["trades"] == 0 and v["coin_flip"]["trades"] == 0)

# 11c. today's plan uses the BUY plan for BUYs, the SELL plan for SELLs
r0 = rls["R0 today's plan"]
b = r0.for_side(1)
check("R0 BUY uses the BUY stop (0.45 of target)", abs(b.stop_u - 0.45 * st["size_median"]) < 1e-9)
check("R0 BUY has the 11-minute clock", b.clock_ticks == 660)
check("R0 SELL keeps the SELL stop (0.6 of target)", abs(r0.for_side(-1).stop_u - 0.6 * st["size_median"]) < 1e-9)
check("R0 locks at entry + cost, not half a spike", abs(r0.lock_u - 1.26) < 1e-9)

# 11d. plan table figures are in average spikes, after spread, losses negative
pt = bee.plan_table(prices, times, idx, st, "BOOM500", 1.26, grid=(0.5, 1.0), samples=200)
check("plan table has rows", len(pt) > 0)
for row in pt:
    if row["side"] == "SELL" and row["avg_win"]:
        # A SELL win is the target or a clock close short of it, less the spread, all in
        # average spikes: never above target minus spread. In price units it would be
        # about 15 times bigger and this would fail.
        check(f"SELL win in spikes at target {row['target_spikes']}",
              0 < row["avg_win"] <= row["target_spikes"] - 1.26 / st["size_mean"] + 1e-9,
              f"{row}")
    check("losses are negative", row["avg_loss"] <= 0, f"{row}")

# 11e. shadow trades are baseline, not TIMI's entries
import datetime as _dt
iso = _dt.datetime.fromtimestamp(times[bee.SPIKE_WINDOW + 100], _dt.timezone.utc).isoformat()
ents = bee.build_entries(times, [{"created_at": iso, "side": "SELL"}],
                         [{"created_at": iso, "side": "SELL"}], coin_flips=0)
check("one real entry from the condition log", sum(1 for e in ents if e[2]) == 1, f"{ents}")
check("the shadow trade is baseline", sum(1 for e in ents if not e[2]) == 1, f"{ents}")
sh = {"closed_at": _dt.datetime.fromtimestamp(times[bee.SPIKE_WINDOW + 400], _dt.timezone.utc).isoformat(),
      "minutes_open": 5, "side": "BUY"}
e2 = bee.build_entries(times, [], [sh], coin_flips=0)
check("shadow open time = close minus minutes open",
      e2 and abs(e2[0][0] - (bee.SPIKE_WINDOW + 100)) <= 1, f"{e2}")

# 11f. a hole in the recording is cut out, not read as a long gap
tt = list(range(0, 1000)) + list(range(5000, 7000))
pp = [1.0] * len(tt)
t2, p2 = bee.longest_stretch(tt, pp)
check("longest unbroken stretch kept", len(t2) == 2000 and t2[0] == 5000)

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)

#!/usr/bin/env python3
"""
Sweep Deriv's contract menu for prices that disagree with the published generator.

The index itself cannot be traded profitably: the mean is zero and that is arithmetic. But Deriv also sells
CONTRACTS on the index, and a contract's fair value depends on the whole distribution, not just its mean. The
distribution is published. So every contract has a computable fair price, and the only question is whether
what Deriv charges matches it.

The specific reason to expect it might not: Boom and Crash are JUMP processes. Tiny moves, then a discrete
leap. The volatility indices are DIFFUSIONS. Barrier mathematics for the two is completely different, not
approximately the same:

    diffusion    P(touch b) from the reflection principle on Brownian motion
    jump         P(touch b) is essentially P(at least one spike arrives) = 1 - (1 - rate)^N

This prices every contract BOTH ways - by simulating the actual published process, and by the diffusion model
a generic pricer would use - and reports where the two disagree. A large disagreement is where a mispricing
can hide, because that is where using the wrong model costs the most. Then it compares both against Deriv's
live quote.

    python3 research/analysis_checker/contract_scan.py models --symbol BOOM500
    python3 research/analysis_checker/contract_scan.py list --symbol BOOM500
    python3 research/analysis_checker/contract_scan.py scan --symbol BOOM500 --pages 40

Nothing here is a forecast. If a quote tracks the diffusion price while the underlying jumps, the gap is an
edge that needs no view on direction at all. If every quote matches the jump price, that is a measurement and
the menu is closed.
"""
import argparse
import asyncio
import json
import math
import os
import sys
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import payoff as pf  # noqa: E402

DEFAULT_URL = "wss://api.derivws.com/trading/v1/options/ws/public"


# ---------------------------------------------------------------- the published process, measured

def fit_jump(prices: Sequence[float], mult: float = 8.0) -> Dict:
    """Recovers the jump parameters from tick history: spike rate, spike size, and the drift between spikes.

    Measured rather than taken from the marketing page, because the drift is what makes the mean zero and it
    is not published anywhere."""
    p = np.asarray(prices, float)
    r = np.diff(p) / p[:-1]
    med = float(np.median(np.abs(r)))
    big = np.abs(r) > mult * max(med, 1e-12)
    n_big = int(big.sum())
    if n_big < 20:
        raise ValueError(f"only {n_big} spikes found; fetch more ticks or lower --mult")
    spikes = r[big]
    quiet = r[~big]
    return {"rate": n_big / len(r), "every": len(r) / n_big,
            "spike_mean_bps": float(spikes.mean() * 1e4), "spike_sd_bps": float(spikes.std(ddof=1) * 1e4),
            "spike_sign": 1 if spikes.mean() > 0 else -1,
            "drift_bps": float(quiet.mean() * 1e4), "quiet_sd_bps": float(quiet.std(ddof=1) * 1e4),
            "gross_mean_bps": float(r.mean() * 1e4), "ticks": len(r), "spikes": n_big}


# ---------------------------------------------------------------- exact pricing for a step process

EXACT_MAX_STEPS = 2000      # above this the integer sums get slow; the normal form takes over


def rw_reaches(n: int, k: int, exact_limit: int = EXACT_MAX_STEPS) -> float:
    """P(a symmetric +/-1 walk reaches +k at some point within n steps).

    Reflection principle: P(max >= k) = 2 P(S_n >= k) - P(S_n = k). Computed in exact integer arithmetic up
    to `exact_limit` steps - verified against brute-force enumeration of every path for n up to 12 - and by
    the Brownian limit 2 Phi(-k/sqrt(n)) above it.

    The case that matters most needs no arithmetic at all: k > n returns exactly zero, because a walk of n
    unit steps cannot reach k. No diffusion model ever returns an exact zero, and that asymmetry is the whole
    point of pricing a step process properly."""
    k, n = abs(int(k)), int(n)
    if k == 0:
        return 1.0
    if k > n:
        return 0.0                         # the hard impossibility
    if n <= exact_limit:
        ge = sum(math.comb(n, u) for u in range((n + k + 1) // 2, n + 1))
        eq = math.comb(n, (n + k) // 2) if (n + k) % 2 == 0 else 0
        return (2 * ge - eq) / (1 << n)    # integers throughout, divided once at the end
    return min(2.0 * pf.norm_cdf(-k / math.sqrt(n)), 1.0)


def rw_ends_above(n: int, k: int = 0, exact_limit: int = EXACT_MAX_STEPS) -> float:
    """P(the walk finishes strictly above +k). Exact integers up to `exact_limit`, normal above."""
    n, k = int(n), int(k)
    if n <= exact_limit:
        lo = (n + k) // 2 + 1
        return sum(math.comb(n, u) for u in range(max(lo, 0), n + 1)) / (1 << n)
    return 1.0 - pf.norm_cdf(k / math.sqrt(n))


def exact_step_contract(step_bps: float, ticks: int, barrier_bps: float) -> Dict:
    """Prices a barrier contract on a fixed-step walk exactly, and says how far it could possibly travel."""
    k = barrier_bps / step_bps
    k_up = math.ceil(k - 1e-12)            # the barrier is crossed once the walk reaches this many steps
    reach = rw_reaches(ticks, k_up)
    return {"steps_to_barrier": k, "steps_needed": k_up, "max_reach_bps": ticks * step_bps,
            "exact": ticks <= EXACT_MAX_STEPS,
            "p_touch": reach, "p_no_touch": 1.0 - reach,
            "p_higher": rw_ends_above(ticks, 0),
            "impossible": k_up > ticks,
            "fair_payout_touch": pf.fair_payout(reach) if reach > 0 else float("inf"),
            "fair_payout_no_touch": pf.fair_payout(1.0 - reach) if reach < 1 else 1.0}


def format_step(rows: List[Dict], step_bps: float, symbol: str) -> str:
    L = [f"EXACT PRICING ON A FIXED-STEP WALK   {symbol}", "",
         f"Every tick moves exactly {step_bps:.4f} bps, up or down. So after N ticks the price cannot have",
         f"moved more than N x {step_bps:.4f} bps, and barrier probabilities are combinatorics rather than",
         "a model. These are exact numbers, not simulations.", "",
         "ticks  barrier   steps needed   furthest possible   P(touch)     fair touch   fair no-touch"]
    if any(not r["exact"] for r in rows):
        L.insert(5, f"Rows over {EXACT_MAX_STEPS} ticks use the Brownian limit rather than exact integers "
                    f"and are marked ~.")
    def payout(x: float) -> str:
        """Readable at any magnitude: an effectively-never contract needs no twenty-eight-digit price."""
        if not math.isfinite(x):
            return "never"
        return f"{x:.3f}" if x < 1e6 else f"{x:.1e}"

    for r in rows:
        touch = "never" if r["impossible"] else payout(r["fair_payout_touch"])
        L.append(f"{r['ticks']:>5}  {r['barrier_bps']:>6.1f}   {r['steps_needed']:>12}   "
                 f"{r['max_reach_bps']:>15.1f}   {r['p_touch']:>10.6f}   {touch:>11}   "
                 f"{r['fair_payout_no_touch']:>12.4f}"
                 + ("   IMPOSSIBLE" if r["impossible"] else ("" if r["exact"] else "   ~")))
    imp = [r for r in rows if r["impossible"]]
    L.append("")
    if imp:
        L += [f"{len(imp)} of {len(rows)} barriers CANNOT be reached in the time allowed.", "",
              "A touch contract on one of those can never pay, so its fair price is zero. A no-touch contract",
              "on one of those is a certainty, so its fair payout is exactly 1.0000 and any payout above that",
              "is a riskless profit. This is the strongest form a mispricing can take, and it needs no model",
              "and no forecast at all - only arithmetic against the step size.", "",
              "The obvious caveat: Deriv may well refuse to quote an unreachable barrier, or quote it at 1.0000.",
              "That is exactly what the live check settles. Fetch quotes for these first:"]
        for r in imp[:8]:
            L.append(f"  {r['ticks']} ticks, barrier {r['barrier_bps']:.1f} bps "
                     f"(needs {r['steps_needed']} steps, only {r['ticks']} available)")
    else:
        L += ["Every barrier tested is reachable, so there are no certainties here. The exact probabilities",
              "above are still worth comparing against Deriv's quotes, since a diffusion pricer would get",
              "them wrong near the step boundaries."]
    return "\n".join(L)


# ---------------------------------------------------------------- two models, same contract

def mc_jump(j: Dict, ticks: int, barrier_bps: float, sims: int = 40000, seed: int = 61) -> Dict:
    """Prices by simulating the measured jump process. Path-dependent, so touch is tracked tick by tick."""
    rng = np.random.default_rng(seed)
    spike = rng.random((sims, ticks)) < j["rate"]
    quiet = rng.normal(j["drift_bps"], j["quiet_sd_bps"], (sims, ticks))
    jumps = rng.normal(j["spike_mean_bps"], max(j["spike_sd_bps"], 1e-9), (sims, ticks))
    r = np.where(spike, jumps, quiet) / 1e4
    path = np.cumsum(np.log1p(r), axis=1) * 1e4           # log points, in bps
    b = abs(barrier_bps)
    return {"p_touch_up": float((path.max(axis=1) >= b).mean()),
            "p_touch_down": float((path.min(axis=1) <= -b).mean()),
            "p_higher": float((path[:, -1] > 0).mean()),
            "p_stays_in": float(((path.max(axis=1) < b) & (path.min(axis=1) > -b)).mean()),
            "model": "jump"}


def mc_diffusion(vol_annual: float, ticks: int, tick_sec: float, barrier_bps: float,
                 sims: int = 40000, seed: int = 61) -> Dict:
    """The same contract under constant volatility: what a generic pricer would say."""
    rng = np.random.default_rng(seed)
    per = vol_annual * math.sqrt(tick_sec / pf.YEAR_SECONDS)
    r = rng.normal(-0.5 * per * per, per, (sims, ticks))
    path = np.cumsum(r, axis=1) * 1e4
    b = abs(barrier_bps)
    return {"p_touch_up": float((path.max(axis=1) >= b).mean()),
            "p_touch_down": float((path.min(axis=1) <= -b).mean()),
            "p_higher": float((path[:, -1] > 0).mean()),
            "p_stays_in": float(((path.max(axis=1) < b) & (path.min(axis=1) > -b)).mean()),
            "model": "diffusion"}


def matched_vol(j: Dict, tick_sec: float) -> float:
    """The constant volatility a diffusion pricer would infer from the same tick history.

    Matching total variance is what any volatility estimator does, and it is exactly the step that throws
    away the jump structure. Both models then agree on variance and disagree on barrier probabilities, which
    isolates the shape of the process as the only difference between them."""
    var_per_tick = (j["rate"] * (j["spike_mean_bps"] ** 2 + j["spike_sd_bps"] ** 2)
                    + (1 - j["rate"]) * (j["drift_bps"] ** 2 + j["quiet_sd_bps"] ** 2)) / 1e8
    mean_per_tick = (j["rate"] * j["spike_mean_bps"] + (1 - j["rate"]) * j["drift_bps"]) / 1e4
    return math.sqrt(max(var_per_tick - mean_per_tick ** 2, 0.0)) * math.sqrt(pf.YEAR_SECONDS / tick_sec)


def compare_models(j: Dict, ticks: int, barrier_bps: float, tick_sec: float = 1.0,
                   sims: int = 40000) -> Dict:
    """Both models on one contract, with the gap that using the wrong one produces."""
    vol = matched_vol(j, tick_sec)
    jp, df = mc_jump(j, ticks, barrier_bps, sims), mc_diffusion(vol, ticks, tick_sec, barrier_bps, sims)
    out = {"ticks": ticks, "barrier_bps": barrier_bps, "matched_vol": vol, "jump": jp, "diffusion": df,
           "gaps": {}}
    for k in ("p_touch_up", "p_touch_down", "p_higher", "p_stays_in"):
        out["gaps"][k] = jp[k] - df[k]
    worst = max(out["gaps"], key=lambda k: abs(out["gaps"][k]))
    out["largest_gap"] = worst
    out["largest_gap_size"] = out["gaps"][worst]
    # A probability gap turns into a payout gap: what the two models say the contract is worth
    out["fair_payout_jump"] = {k: pf.fair_payout(jp[k]) for k in out["gaps"] if jp[k] > 0}
    out["fair_payout_diffusion"] = {k: pf.fair_payout(df[k]) for k in out["gaps"] if df[k] > 0}
    return out


def format_models(rows: List[Dict], j: Dict, symbol: str) -> str:
    L = [f"TWO MODELS, ONE CONTRACT MENU   {symbol}", "",
         f"Measured from {j['ticks']:,} ticks: a spike every {j['every']:.0f} ticks, "
         f"average {j['spike_mean_bps']:+.1f} bps,",
         f"drift {j['drift_bps']:+.4f} bps per quiet tick, gross mean {j['gross_mean_bps']:+.4f} bps "
         f"(zero, as expected).", "",
         f"Both models carry the same total variance, so the ONLY difference between them is the shape of the",
         f"process. Equivalent constant volatility: {rows[0]['matched_vol'] * 100:.1f}% a year.", "",
         "ticks  barrier   contract         jump    diffusion   gap   fair payout (jump / diffusion)"]
    for r in rows:
        for k, label in (("p_touch_up", "touch up"), ("p_touch_down", "touch down"),
                         ("p_stays_in", "stays inside"), ("p_higher", "ends higher")):
            jv, dv, g = r["jump"][k], r["diffusion"][k], r["gaps"][k]
            pay = ""
            if jv > 0.001 and dv > 0.001:
                pay = f"{pf.fair_payout(jv):>8.3f} / {pf.fair_payout(dv):>8.3f}"
            star = "  <<<" if abs(g) > 0.05 else ""
            L.append(f"{r['ticks']:>5}  {r['barrier_bps']:>6.0f}   {label:<15} {jv:>6.3f}   "
                     f"{dv:>8.3f}  {g:>+6.3f}   {pay}{star}")
    big = [r for r in rows if abs(r["largest_gap_size"]) > 0.05]
    L.append("")
    if big:
        L += ["WHERE THE MODELS DISAGREE MOST (marked <<<)", "",
              "These are the contracts where pricing with the wrong model is most expensive. That is where a",
              "mispricing can hide, and it is the only part of the menu worth fetching live quotes for.",
              "Compare the fair payouts: if Deriv's quote sits near the diffusion column while the underlying",
              "actually jumps, the gap is an edge with no view on direction in it.", ""]
        for r in big:
            L.append(f"  {r['ticks']} ticks, barrier {r['barrier_bps']:.0f} bps: {r['largest_gap']} differs by "
                     f"{r['largest_gap_size']:+.3f}")
    else:
        L += ["The two models agree everywhere tested, to within 5 percentage points. On this contract grid the",
              "jump structure does not change the fair price enough to create a mispricing, whatever model",
              "Deriv uses. Widen the grid before concluding; a barrier near one spike's size is where the",
              "difference should be largest."]
    L += ["", "Both columns are simulated from the measured process, so they inherit its sampling error.",
          "Treat a gap under about 0.01 as noise, and re-run with more simulations before acting on one."]
    return "\n".join(L)


# ---------------------------------------------------------------- live menu

GATEWAYS = ["wss://api.derivws.com/trading/v1/options/ws/public",
            "wss://ws.derivws.com/websockets/v3?app_id=1",
            "wss://ws.binaryws.com/websockets/v3?app_id=1"]

# A refused connection says nothing about the request; an API error says everything. Reporting the LAST
# attempt buried "TradingDurationNotAllowed" - the symbol, contract type and barrier were all accepted and
# only the duration was wrong - under an HTTP 520 from a dead gateway, and a line was closed on it.
TRANSPORT = ("520", "502", "503", "timed out", "rejected WebSocket", "onnection")


def best_error(tried) -> str:
    """The most informative failure: an answer from the API beats a failure to reach it."""
    msgs = [t.split(": ", 1)[-1].strip() for t in tried if ": " in t]
    real = [m for m in msgs if not any(k in m for k in TRANSPORT)]
    return (real or msgs or ["no reply"])[0]


def api(request: Dict, url: Optional[str] = None, timeout: int = 25) -> Dict:
    """One request against one gateway. Raises with the API's own message, never a paraphrase."""
    try:
        import websockets
    except ImportError:
        raise SystemExit("pip install --user websockets")
    url = url or os.environ.get("TIMI_DERIV_URL") or GATEWAYS[0]

    async def go() -> Dict:
        async with websockets.connect(url, open_timeout=timeout, close_timeout=5) as ws:
            await ws.send(json.dumps(request))
            for _ in range(12):
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
                if msg.get("error"):
                    e = msg["error"]
                    raise RuntimeError(f"{e.get('code', '?')}: {e.get('message', 'refused')}")
                if msg.get("msg_type") not in (None, "ping"):
                    return msg
        raise RuntimeError("no reply within the message limit")

    return asyncio.run(go())


_DEAD: set = set()          # gateways that refused the connection in this run

# Deriv answers two different kinds of "no". InputValidationFailed means it did not understand the request
# shape, so another shape is worth trying. Anything else - a barrier it dislikes, a duration it does not
# offer - means the shape WAS understood and the objection is to the contents, so trying further shapes
# only produces noise and buries the one error that carried the information.
SHAPE_REJECTED = ("InputValidationFailed", "Input validation failed")


def shape_understood(msg: str) -> bool:
    return not any(k in msg for k in SHAPE_REJECTED) and not any(k in msg for k in TRANSPORT)


def try_api(request_variants: List[Dict], urls: Optional[Sequence[str]] = None,
            verbose: bool = True) -> Tuple[Optional[Dict], List[str]]:
    """Every combination of request shape and gateway, collecting what each one actually said.

    Deriv runs more than one gateway and they take different field names, so a single failure tells you
    nothing. Reporting the real errors is the difference between "check the code" and knowing whether the
    endpoint exists, the symbol is wrong, or the gateway does not serve that call."""
    tried: List[str] = []
    live = [u for u in (urls or GATEWAYS) if u not in _DEAD] or list(urls or GATEWAYS)
    for url in live:
        host = url.split("//")[-1].split("/")[0]
        for req in request_variants:
            label = f"{host} {','.join(k for k in req if k not in ('passthrough',))}"
            try:
                msg = api(req, url)
            except Exception as e:
                msg = str(e)
                tried.append(f"  {label}: {msg[:95]}")
                if verbose:
                    print(f"    tried {label} -> {msg[:80]}", flush=True)
                if any(k in msg for k in TRANSPORT):
                    # the host is unreachable, not the request wrong: stop dialling it this run
                    _DEAD.add(url)
                    if verbose:
                        print(f"    ({host} is unreachable; skipping it for the rest of this run)",
                              flush=True)
                    break
                if shape_understood(msg):
                    # this gateway read the request and objected to its contents. No other SHAPE will
                    # change that, so move to the next gateway, which may serve a different universe.
                    break
                continue
            tried.append(f"  {label}: replied with keys {sorted(msg)[:6]}")
            if verbose:
                print(f"    tried {label} -> replied", flush=True)
            return msg, tried
    return None, tried


def list_contracts(symbol: str, url: Optional[str] = None, verbose: bool = True) -> List[Dict]:
    """Everything Deriv will sell on this symbol, with its barrier and duration limits.

    This is the search space. A market maker quoting dozens of contract types across fifty indices,
    continuously, is pricing a great many things, and they do not all have to be right."""
    variants = [{"contracts_for": symbol, "currency": "USD", "product_type": "basic"},
                {"contracts_for": symbol, "underlying_symbol": symbol, "currency": "USD"},
                {"contracts_for": symbol},
                {"contracts_for_company": symbol, "currency": "USD"}]
    msg, tried = try_api(variants, [url] if url else None, verbose)
    if msg is None:
        raise RuntimeError("no gateway served a contract list for " + symbol + ".\n"
                           + "\n".join(tried)
                           + "\n  If every line says the symbol is invalid, get the code from symbols.py."
                           + "\n  If they say the call is unknown, this gateway does not serve contracts_for"
                           + "\n  and the menu has to be read from the Deriv website instead.")
    body = msg.get("contracts_for") or msg.get("contracts_for_company") or {}
    rows = body.get("available") if isinstance(body, dict) else None
    if not rows:
        raise RuntimeError(f"a gateway replied for {symbol} but with no contract list.\n"
                           f"  reply keys: {sorted(msg)}\n"
                           f"  body keys: {sorted(body) if isinstance(body, dict) else type(body).__name__}\n"
                           f"  That is a response-shape change, not a bad symbol. Paste this and it can be"
                           f" parsed.")
    return rows


def format_contracts(rows: List[Dict], symbol: str) -> str:
    by: Dict[str, List[Dict]] = {}
    for c in rows:
        by.setdefault(c.get("contract_category_display") or c.get("contract_category") or "other", []).append(c)
    L = [f"CONTRACT MENU  {symbol}   {len(rows)} entries", ""]
    for cat, items in sorted(by.items()):
        kinds = sorted({c.get("contract_display") or c.get("contract_type", "?") for c in items})
        durs = sorted({f"{c.get('min_contract_duration', '?')}-{c.get('max_contract_duration', '?')}"
                       for c in items})
        barr = sorted({str(c.get("barrier_category")) for c in items if c.get("barrier_category")})
        L += [f"{cat}  ({len(items)})",
              f"  types: {', '.join(kinds)[:110]}",
              f"  durations: {', '.join(durs)[:90]}"]
        if barr:
            L.append(f"  barriers: {', '.join(barr)[:90]}")
        L.append("")
    L += ["Each category is priced by its own formula. The ones with barriers are where a jump process and a",
          "diffusion disagree, so those are the ones to price both ways first."]
    return "\n".join(L)


# ---------------------------------------------------------------- live quotes

def spot_price(symbol: str, verbose: bool = False) -> float:
    """Current quote, needed to turn a barrier in bps into the absolute offset Deriv wants."""
    msg, tried = try_api([{"ticks": symbol}, {"ticks": symbol, "subscribe": 0},
                          {"ticks_history": symbol, "count": 1, "end": "latest", "style": "ticks"}],
                         verbose=verbose)
    if msg is None:
        raise RuntimeError("could not read a spot price. What each gateway said:\n" + "\n".join(tried))
    if isinstance(msg.get("tick"), dict) and msg["tick"].get("quote") is not None:
        return float(msg["tick"]["quote"])
    h = msg.get("history") or {}
    if h.get("prices"):
        return float(h["prices"][-1])
    raise RuntimeError(f"a gateway replied but carried no price. Keys: {sorted(msg)}")


def quote_barrier(symbol: str, ticks: int, barrier_bps: float, spot: float, side: str = "NOTOUCH",
                  verbose: bool = True, unit: str = "t", decimals: int = 2) -> Dict:
    """Ask Deriv to price one barrier contract. Returns what it said, including a refusal.

    A refusal is a real answer here, not a failure: if Deriv will not quote an unreachable barrier then the
    arithmetic, however certain, cannot be turned into a position, and the line closes."""
    # Deriv takes at most two decimals on a barrier offset. Rounding moves the barrier, so the realised
    # offset is returned and fair value must be recomputed at it: pricing the requested barrier against a
    # quote for a different one is a bias, not a rounding detail.
    want = spot * barrier_bps / 1e4
    offset = round(want, decimals)
    if offset <= 0:
        offset = 10.0 ** (-decimals)
    bar = f"{'+' if side in ('NOTOUCH', 'ONETOUCH') else ''}{offset:.{decimals}f}"
    base = {"proposal": 1, "amount": 1, "basis": "stake", "contract_type": side,
            "currency": "USD", "duration": int(ticks), "duration_unit": unit, "barrier": bar}
    variants = [dict(base, underlying_symbol=symbol),
                dict(base, symbol=symbol),
                dict(base, symbol=symbol, product_type="basic")]
    msg, tried = try_api(variants, verbose=verbose)
    out = {"symbol": symbol, "ticks": ticks, "barrier_bps": barrier_bps, "side": side,
           "offset": offset, "offset_wanted": want, "spot": spot, "tried": tried,
           "barrier_bps_used": offset / spot * 1e4 if spot else barrier_bps}
    if msg is None:
        out.update({"quoted": False, "why": best_error(tried)})
        return out
    p = msg.get("proposal") or {}
    payout = p.get("payout")
    if payout is None:
        out.update({"quoted": False, "why": f"replied with no payout; keys {sorted(msg)}"})
        return out
    out.update({"quoted": True, "payout": float(payout), "ask": float(p.get("ask_price", 1.0)),
                "display": p.get("longcode", "")})
    out["multiple"] = out["payout"] / out["ask"] if out["ask"] else float("nan")
    return out


def format_quotes(rows: List[Dict], impossible: Dict) -> str:
    """impossible maps (ticks, barrier_bps) -> True when no path can reach the barrier."""
    L = ["LIVE QUOTES ON UNREACHABLE BARRIERS", "",
         "ticks  barrier   reachable   Deriv quoted   payout per 1 staked   verdict"]
    riskless = []
    for r in rows:
        key = (r["ticks"], r["barrier_bps"])
        imp = impossible.get(key, False)
        reach = "no" if imp else "yes"
        if not r["quoted"]:
            v = "refused" if imp else "refused"
            L.append(f"{r['ticks']:>5}  {r['barrier_bps']:>6.1f}   {reach:>9}   {'no':>12}   "
                     f"{'-':>19}   {v}")
            L.append(f"         {r['why'][:90]}")
            continue
        m = r["multiple"]
        if imp and m > 1.0:
            v = "RISKLESS PROFIT"
            riskless.append((r, m))
        elif imp:
            v = "priced at or below certainty"
        else:
            v = "reachable, ordinary bet"
        L.append(f"{r['ticks']:>5}  {r['barrier_bps']:>6.1f}   {reach:>9}   {'yes':>12}   "
                 f"{m:>19.4f}   {v}")
    L.append("")
    n_imp = sum(1 for r in rows if impossible.get((r["ticks"], r["barrier_bps"]), False))
    n_q = sum(1 for r in rows if r["quoted"] and impossible.get((r["ticks"], r["barrier_bps"]), False))
    whys = [r.get("why", "") for r in rows if not r["quoted"]]
    joined = " ".join(whys)
    if n_imp and n_q == 0 and "uration" in joined:
        L += ["NOT AN ANSWER. Deriv refused the DURATION, not the barrier: the symbol, the contract type and",
              "the barrier were all accepted. This says nothing about whether an unreachable barrier can be",
              "quoted, only that this duration is not offered. Run the offers command to find what is."]
    elif n_imp and n_q == 0 and whys and all(any(k in w for k in TRANSPORT) for w in whys):
        L += ["NO ANSWER. Every attempt failed to reach a gateway, so nothing was tested. Retry."]
    elif n_imp and n_q == 0:
        L += [f"Deriv quoted none of the {n_imp} unreachable barriers, and refused on their own terms:",
              "  " + best_error(["x: " + w for w in whys]),
              "That closes this line. The arithmetic is still correct and still certain, but a certainty you",
              "cannot take a position in is not an edge."]
    elif riskless:
        best, m = max(riskless, key=lambda x: x[1])
        L += [f"{len(riskless)} unreachable barrier(s) quoted above certainty. Best: {best['ticks']} ticks at "
              f"{best['barrier_bps']:.1f} bps paying {m:.4f} per 1 staked.",
              "Before risking anything: place ONE minimum-size trade and let it settle. A quote is not a fill,",
              "and the gap between them is where this kind of thing usually dies."]
    elif n_q:
        L += [f"Deriv quoted {n_q} of {n_imp} unreachable barriers, none above 1.0000.",
              "It prices a certainty as a certainty, so there is nothing to collect."]
    return "\n".join(L)


# ---------------------------------------------------------------- what is actually offered

DURATIONS = [(n, "t") for n in (1, 2, 3, 5, 8, 10, 15, 20, 30, 60)] + \
            [(15, "s"), (30, "s"), (60, "s"), (120, "s"), (5, "m"), (15, "m"), (60, "m"), (1, "h")]
PROBE_BARRIERS = (0.5, 1.0, 2.0, 5.0, 10.0, 25.0, 50.0, 100.0)


def classify(why: str) -> str:
    """Which part of the request Deriv objected to. The distinction decides what to try next."""
    w = why.lower()
    if any(k in w for k in ("520", "502", "503", "timed out", "websocket", "onnection")):
        return "unreachable"
    if "duration" in w:
        return "duration"
    if "at least" in w and "pip" in w:
        return "barrier too near"
    if "decimal" in w:
        return "barrier decimals"
    if "barrier" in w:
        return "barrier"
    if "contract" in w and "type" in w:
        return "contract type"
    if "symbol" in w or "underlying" in w:
        return "symbol"
    return "other"


def probe_offers(symbol: str, spot: float, side: str = "NOTOUCH", barrier_bps: float = 10.0,
                 durations=DURATIONS, verbose: bool = False) -> List[Dict]:
    """Which durations this contract is offered for, by asking one at a time.

    A quote request carries a symbol, a contract type, a duration and a barrier, and Deriv refuses the
    whole thing naming only the first problem it finds. So a single refusal cannot tell you which part was
    wrong, and the only way to learn what is on offer is to vary one part at a time."""
    out = []
    for n, unit in durations:
        r = quote_barrier(symbol, n, barrier_bps, spot, side, verbose=verbose, unit=unit)
        out.append({"n": n, "unit": unit, "ok": r["quoted"],
                    "why": r.get("why", ""), "problem": "" if r["quoted"] else classify(r.get("why", "")),
                    "multiple": r.get("multiple")})
    return out


def probe_barrier_range(symbol: str, spot: float, n: int, unit: str, side: str = "NOTOUCH",
                        barriers=PROBE_BARRIERS, verbose: bool = False) -> List[Dict]:
    """At a duration Deriv accepts, which barriers does it accept?"""
    out = []
    for b in barriers:
        r = quote_barrier(symbol, n, b, spot, side, verbose=verbose, unit=unit)
        out.append({"barrier_bps": b, "ok": r["quoted"], "why": r.get("why", ""),
                    "problem": "" if r["quoted"] else classify(r.get("why", "")),
                    "multiple": r.get("multiple")})
    return out


def format_offers(symbol: str, step_bps: float, durs: List[Dict], bars: Optional[List[Dict]],
                  at: Optional[tuple]) -> str:
    L = [f"WHAT DERIV OFFERS   {symbol}   step {step_bps:.4f} bps", "",
         "duration     offered   objection"]
    for d in durs:
        L.append(f"{d['n']:>5} {d['unit']}     {'yes' if d['ok'] else 'no':>7}   {d['problem']}")
    ok = [d for d in durs if d["ok"]]
    if not ok:
        probs = {d["problem"] for d in durs}
        units = {d["unit"] for d in durs}
        L += ["", f"No duration was accepted, across {len(durs)} tried."]
        if probs == {"unreachable"}:
            L.append("Every attempt failed to reach a gateway, so nothing was tested. Retry.")
        elif probs == {"duration"} and len(units) > 1:
            # Deriv names the duration even when the real answer is that the contract does not exist here.
            # Nothing from the shortest tick to the longest time window being allowed is not a duration
            # problem; it is the contract type being absent, reported under the wrong label.
            L += ["Every one was refused as a duration, from the shortest tick to the longest time window.",
                  "That is not a duration problem. THIS CONTRACT TYPE IS NOT OFFERED ON THIS SYMBOL, and",
                  "Deriv is reporting it under the wrong label. There is nothing here to price or to quote."]
        elif probs == {"contract type"}:
            L.append("Deriv named the contract type itself: it is not offered on this symbol.")
        else:
            L.append(f"Objections seen: {', '.join(sorted(p for p in probs if p))}.")
        return "\n".join(L)
    L += ["", f"{len(ok)} duration(s) offered: " + ", ".join(f"{d['n']}{d['unit']}" for d in ok)]
    if bars and at:
        n, unit = at
        reach = n * step_bps if unit == "t" else None
        L += ["", f"barriers at {n}{unit}" + (f" (the price cannot move more than {reach:.3f} bps in {n} "
                                              f"ticks)" if reach else ""), "",
              "barrier   offered   reachable   payout per 1 staked"]
        money = []
        for b in bars:
            r = "-" if reach is None else ("no" if b["barrier_bps"] > reach else "yes")
            pay = f"{b['multiple']:.4f}" if b["ok"] and b.get("multiple") else "-"
            L.append(f"{b['barrier_bps']:>7.1f}   {'yes' if b['ok'] else 'no':>7}   {r:>9}   {pay:>19}"
                     + ("" if b["ok"] else f"   {b['problem']}"))
            if b["ok"] and r == "no" and b.get("multiple", 0) > 1.0:
                money.append(b)
        L.append("")
        if money:
            best = max(money, key=lambda x: x["multiple"])
            L += [f"QUOTED AND UNREACHABLE: {best['barrier_bps']:.1f} bps at {n}{unit} pays "
                  f"{best['multiple']:.4f} per 1 staked on a no-touch that cannot lose.",
                  "Place ONE minimum-size trade and let it settle before anything else. A quote is not a fill."]
        elif reach is not None and all(b["barrier_bps"] <= reach or not b["ok"] for b in bars):
            L += ["Every barrier Deriv offers at this duration is reachable, so none of them is a certainty.",
                  "That is the answer: the unreachable barriers exist in the arithmetic but not on the menu."]
        else:
            L += ["No unreachable barrier was both offered and priced above 1.0000."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("models", "list", "scan", "step", "quote", "offers"):
        s = sub.add_parser(name)
        s.add_argument("--symbol", default="BOOM500")
        s.add_argument("--pages", type=int, default=40)
        s.add_argument("--sims", type=int, default=40000)
        s.add_argument("--mult", type=float, default=8.0)
        s.add_argument("--tick-seconds", type=float, default=1.0)
        s.add_argument("--ticks", default="60,300,900")
        s.add_argument("--barriers", default="10,25,50,100")
        s.add_argument("--side", default="NOTOUCH", help="NOTOUCH or ONETOUCH")
        s.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd == "offers":
        from analysis_checker import predictability as prd
        from analysis_checker import tick_scalp as ts
        print(f"{a.symbol}: loading ticks to measure the step size ...", flush=True)
        sd = prd.step_size(ts.load_ticks(a.symbol, min(a.pages, 10))["p"])
        step = sd.get("step_bps", 0.0)
        spot = spot_price(a.symbol, verbose=not a.quiet)
        print(f"spot {spot}, step {step:.4f} bps")
        print("probing durations ...", flush=True)
        durs = probe_offers(a.symbol, spot, a.side, verbose=not a.quiet)
        ok = [d for d in durs if d["ok"]]
        bars, at = None, None
        if ok:
            tick_ok = [d for d in ok if d["unit"] == "t"]
            pick = max(tick_ok, key=lambda d: d["n"]) if tick_ok else ok[0]
            at = (pick["n"], pick["unit"])
            print(f"probing barriers at {at[0]}{at[1]} ...", flush=True)
            bars = probe_barrier_range(a.symbol, spot, at[0], at[1], a.side, verbose=not a.quiet)
        print()
        print(format_offers(a.symbol, step, durs, bars, at))
        return
    if a.cmd == "quote":
        from analysis_checker import predictability as prd
        from analysis_checker import tick_scalp as ts
        print(f"{a.symbol}: loading ticks to measure the step size ...", flush=True)
        sd = prd.step_size(ts.load_ticks(a.symbol, min(a.pages, 10))["p"])
        if not sd.get("deterministic"):
            raise SystemExit(f"{a.symbol} does not move in fixed steps; nothing here is exactly impossible")
        spot = spot_price(a.symbol, verbose=not a.quiet)
        print(f"spot {spot}, step {sd['step_bps']:.4f} bps")
        rows, imp = [], {}
        for t in [int(x) for x in a.ticks.split(",")]:
            for b in [float(x) for x in a.barriers.split(",")]:
                imp[(t, b)] = exact_step_contract(sd["step_bps"], t, b)["impossible"]
                rows.append(quote_barrier(a.symbol, t, b, spot, a.side, verbose=not a.quiet))
        print()
        print(format_quotes(rows, imp))
        return
    if a.cmd == "step":
        from analysis_checker import predictability as prd
        from analysis_checker import tick_scalp as ts
        print(f"{a.symbol}: loading {a.pages} pages of ticks ...", flush=True)
        p = ts.load_ticks(a.symbol, a.pages)["p"]
        sd = prd.step_size(p)
        if not sd.get("deterministic"):
            raise SystemExit(f"{a.symbol} does not move in fixed steps "
                             f"({sd.get('distinct_sizes', '?')} distinct sizes); use the models command instead")
        rows = []
        for t in [int(x) for x in a.ticks.split(",")]:
            for b in [float(x) for x in a.barriers.split(",")]:
                r = exact_step_contract(sd["step_bps"], t, b)
                r.update({"ticks": t, "barrier_bps": b})
                rows.append(r)
        print()
        print(format_step(rows, sd["step_bps"], a.symbol))
        return
    if a.cmd == "list":
        print(f"asking each gateway for the contract menu on {a.symbol} ...", flush=True)
        print(format_contracts(list_contracts(a.symbol), a.symbol))
        return

    from analysis_checker import tick_scalp as ts
    from analysis_checker import trials
    print(f"{a.symbol}: loading {a.pages} pages of ticks ...", flush=True)
    j = fit_jump(ts.load_ticks(a.symbol, a.pages)["p"], a.mult)
    rows = []
    for t in [int(x) for x in a.ticks.split(",")]:
        for b in [float(x) for x in a.barriers.split(",")]:
            rows.append(compare_models(j, t, b, a.tick_seconds, a.sims))
            print(f"  {t} ticks, barrier {b:.0f} bps done", flush=True)
    trials.record(f"contract models {a.symbol}", len(rows))
    print()
    print(format_models(rows, j, a.symbol))
    if a.cmd == "scan":
        print("\nLive menu:")
        try:
            print(format_contracts(list_contracts(a.symbol), a.symbol))
        except Exception as e:
            print(str(e))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Touch quote scan: is Deriv pricing short touch contracts as if the barrier were watched continuously?

A touch on a Deriv synthetic is checked only at ticks. The textbook closed-form touch price assumes the
barrier is watched continuously, which overstates the touch probability on short contracts by a large
margin: at 5 ticks and a barrier one tick-sd away, 0.655 continuous against 0.489 at ticks. If Deriv's
quotes follow the continuous formula, the NO TOUCH side is underpriced by more than any markup.

This script only ASKS FOR QUOTES. It sends contracts_for, ticks_history and proposal requests. It never
sends buy, never authorises, and needs no token. Nothing it does can open a position.

WHAT IT DOES, PER SYMBOL
    1. contracts_for: is ONETOUCH / NOTOUCH offered, and at which durations (ticks, seconds, minutes).
       Step indices are expected to show none; that answer is printed and the symbol is skipped.
    2. ticks_history (5,000 ticks): pip size, tick interval, measured per-tick volatility.
    3. proposal, basis payout, for ONETOUCH and NOTOUCH at each duration and each barrier offset
       (+/- k tick-sd, k in 0.5 1 1.5 2 3), rounded to the symbol's pip.
    4. Prices each cell three ways:
         cont   2 x (1 - Phi(d)), the continuous-monitoring formula
         disc   Monte Carlo of n Gaussian ticks, touch checked at each tick (what actually settles)
         boot   the same, resampling the symbol's own recent tick returns (fat tails included)
    5. Deriv's implied touch probability: ask(ONETOUCH)/payout, and 1 - ask(NOTOUCH)/payout.
       Their midpoint strips a symmetric markup and is compared with cont and disc. Whichever it sits
       closer to is the model Deriv is using.
    6. Buyer's edge per cell = fair value (disc) - ask/payout. Positive means the contract is underpriced.

HOW TO READ IT
    - "Deriv mid sits closer to: DISCRETE" closes the line. Deriv prices the tick monitoring correctly.
    - "closer to: CONTINUOUS" with positive NOTOUCH edges is the finding. Run it a second time on another
      day before believing it, and remember Deriv's terms let it reverse trades it calls a pricing error.
    - The tick window is not documented. The fair value is shown for n-1, n and n+1 ticks so you can see
      how much that question matters; contract history from a demo account settles it.

    python3 research/analysis_checker/touch_quote_scan.py
    python3 research/analysis_checker/touch_quote_scan.py --symbols R_100,1HZ100V --durations 5,10
    python3 research/analysis_checker/touch_quote_scan.py --sigma measured
    python3 research/analysis_checker/touch_quote_scan.py --symbols stpRNG --list-only

Output: a table per symbol and data/touch_quote_scan_<UTC timestamp>.csv. Paste the printed summary back.
"""
import argparse
import asyncio
import csv
import json
import math
import os
import re
import sys
import time
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
sys.path.insert(0, os.path.dirname(HERE))

APP_ID = os.environ.get("DERIV_APP_ID", "1089")
GATEWAYS = [
    "wss://ws.derivws.com/websockets/v3?app_id={app}",
    "wss://ws.binaryws.com/websockets/v3?app_id={app}",
    "wss://green.derivws.com/websockets/v3?app_id={app}",
    # The three above returned HTTP 520 for this account on app_id=1. If app_id 1089 fixes that they are
    # the right hosts, because they serve contracts_for and ticks_history. This last one is the only
    # gateway that has answered here so far, so fall through to it rather than giving up.
    "wss://api.derivws.com/trading/v1/options/ws/public",
]
DEFAULT_SYMBOLS = ["R_10", "R_100", "1HZ10V", "1HZ100V", "stpRNG"]
DEFAULT_KS = (0.5, 1.0, 1.5, 2.0, 3.0)
DEFAULT_TICKS = (5, 7, 10)
YEAR_SECONDS = 365 * 86400
PAYOUT = 10.0
N_PATHS = 400_000
SEED = 20261212
FORBIDDEN = ("buy", "sell", "authorize", "transfer", "cashier", "topup_virtual")


# ---------------------------------------------------------------- pricing (pure, tested offline)

def phi_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def cont_touch(d_sd: float, n: float) -> float:
    """Continuous-monitoring touch probability for a driftless Brownian motion.
    d_sd is the barrier distance in per-tick standard deviations, n the number of ticks."""
    if n <= 0:
        return 0.0
    d = abs(d_sd)
    if d == 0:
        return 1.0
    return 2.0 * (1.0 - phi_cdf(d / math.sqrt(n)))


def bgk_touch(d_sd: float, n: float, beta: float = 0.5826) -> float:
    """Broadie-Glasserman-Kou: continuous formula with the barrier shifted out by beta tick-sd."""
    return cont_touch(abs(d_sd) + beta, n)


def simulate_max(increments: np.ndarray, n_max: int) -> Dict[int, Tuple[np.ndarray, np.ndarray]]:
    """increments: (paths, n_max) array of per-tick log moves. Returns, for each n, the running max and
    running min over ticks 1..n of the cumulative path (entry tick excluded, its offset is zero)."""
    path = np.cumsum(increments[:, :n_max], axis=1)
    hi = np.maximum.accumulate(path, axis=1)
    lo = np.minimum.accumulate(path, axis=1)
    return {n: (hi[:, n - 1], lo[:, n - 1]) for n in range(1, n_max + 1)}


def disc_touch(extremes: Dict[int, Tuple[np.ndarray, np.ndarray]], n: int, b_log: float) -> Tuple[float, float]:
    """Touch probability checked only at ticks, with its Monte Carlo standard error.
    b_log is the barrier as a log distance from the entry spot, signed (+ up, - down)."""
    if n < 1 or n not in extremes:
        return float("nan"), float("nan")
    hi, lo = extremes[n]
    hit = (hi >= b_log) if b_log > 0 else (lo <= b_log)
    p = float(hit.mean())
    se = math.sqrt(max(p * (1 - p), 1e-12) / len(hit))
    return p, se


def gaussian_increments(sigma: float, n_max: int, paths: int = N_PATHS, seed: int = SEED) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.standard_normal((paths, n_max)) * sigma


def bootstrap_increments(returns: np.ndarray, n_max: int, paths: int = N_PATHS, seed: int = SEED + 1) -> np.ndarray:
    r = np.asarray(returns, float)
    r = r[np.isfinite(r)]
    r = r - r.mean()                               # the index is built driftless; remove sample noise
    rng = np.random.default_rng(seed)
    return r[rng.integers(0, len(r), size=(paths, n_max))]


def published_vol(symbol: str) -> Optional[float]:
    """R_100 -> 1.00, 1HZ75V -> 0.75. None when the code carries no published volatility."""
    m = re.fullmatch(r"R_(\d+)", symbol) or re.fullmatch(r"1HZ(\d+)V", symbol)
    return int(m.group(1)) / 100.0 if m else None


def round_to_pip(x: float, pip: float) -> float:
    return round(round(x / pip) * pip, 10)


def offset_str(x: float, decimals: int) -> str:
    s = f"{abs(x):.{decimals}f}"
    return ("+" if x > 0 else "-") + s


def parse_duration(s: str) -> Tuple[int, str]:
    """'5t' -> (5, 't'), '15s' -> (15, 's'), '1m' -> (1, 'm'), '1d' -> (1, 'd')."""
    m = re.fullmatch(r"\s*(\d+)\s*([tsmhd])\s*", str(s))
    if not m:
        raise ValueError(f"cannot read duration {s!r}")
    return int(m.group(1)), m.group(2)


UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def touch_offers(contracts_for: dict) -> List[dict]:
    """The ONETOUCH / NOTOUCH rows of a contracts_for reply, whichever gateway shape answered."""
    body = contracts_for.get("contracts_for", contracts_for)
    rows = body.get("available", []) if isinstance(body, dict) else []
    out = []
    for r in rows:
        ct = str(r.get("contract_type", "")).upper()
        cat = str(r.get("contract_category", "")).lower()
        if ct in ("ONETOUCH", "NOTOUCH") or cat == "touchnotouch":
            out.append(r)
    return out


def plan_durations(offers: List[dict], want_ticks: Sequence[int], tick_interval: float) -> List[Tuple[int, str, int]]:
    """Durations to quote as (value, unit, ticks). Ticks when offered; otherwise the shortest second or
    minute durations allowed, converted to ticks with the measured tick interval."""
    lo_t, hi_t, lo_s = None, None, None
    for r in offers:
        try:
            vmin, umin = parse_duration(r.get("min_contract_duration", ""))
            vmax, umax = parse_duration(r.get("max_contract_duration", ""))
        except ValueError:
            continue
        if umin == "t":
            lo_t = vmin if lo_t is None else min(lo_t, vmin)
            hi_t = (vmax if umax == "t" else 10 ** 6) if hi_t is None else max(hi_t, vmax if umax == "t" else 10 ** 6)
        else:
            secs = vmin * UNIT_SECONDS[umin]
            lo_s = secs if lo_s is None else min(lo_s, secs)
    if lo_t is not None:
        return [(n, "t", n) for n in want_ticks if lo_t <= n <= hi_t]
    if lo_s is not None:
        plan = []
        for mult in (1, 2, 3):
            secs = lo_s * mult
            unit, val = ("m", secs // 60) if secs % 60 == 0 and secs >= 60 else ("s", secs)
            plan.append((int(val), unit, max(1, int(round(secs / max(tick_interval, 1e-9))))))
        return plan
    return []


def classify(rows: List[dict]) -> Tuple[str, float, float]:
    """Which model Deriv's markup-stripped mid sits closer to, by mean absolute distance across cells."""
    dc = [abs(r["deriv_mid"] - r["cont"]) for r in rows if r.get("deriv_mid") is not None]
    dd = [abs(r["deriv_mid"] - r["disc"]) for r in rows if r.get("deriv_mid") is not None]
    if not dc:
        return "NO QUOTES", float("nan"), float("nan")
    mc, md = float(np.mean(dc)), float(np.mean(dd))
    if abs(mc - md) < 0.01:
        return "UNCLEAR (within 1 point)", mc, md
    return ("CONTINUOUS" if mc < md else "DISCRETE"), mc, md


# ---------------------------------------------------------------- the Deriv connection (quotes only)

class Gateway:
    def __init__(self, timeout: float = 20.0, pause: float = 0.25, url: Optional[str] = None):
        self.timeout, self.pause, self.url_override = timeout, pause, url
        self.ws, self.url, self.req = None, None, 0

    async def open(self):
        import websockets  # noqa: imported here so the offline tests need no network library
        urls = [self.url_override] if self.url_override else [g.format(app=APP_ID) for g in GATEWAYS]
        errs = []
        for u in urls:
            try:
                self.ws = await asyncio.wait_for(websockets.connect(u, max_size=2 ** 24), self.timeout)
                self.url = u
                return
            except Exception as e:  # report every gateway's own reason
                errs.append(f"{u.split('?')[0]}: {type(e).__name__}: {e}")
        raise RuntimeError("no gateway answered:\n  " + "\n  ".join(errs))

    async def call(self, msg: dict) -> dict:
        if any(k in msg for k in FORBIDDEN):
            raise RuntimeError("this script never sends buy, sell or authorise requests")
        self.req += 1
        msg = dict(msg, req_id=self.req)
        await self.ws.send(json.dumps(msg))
        while True:
            raw = await asyncio.wait_for(self.ws.recv(), self.timeout)
            rep = json.loads(raw)
            if rep.get("req_id") == self.req:
                await asyncio.sleep(self.pause)
                return rep

    async def close(self):
        if self.ws is not None:
            await self.ws.close()


async def get_contracts(gw: Gateway, symbol: str) -> Tuple[Optional[dict], str]:
    shapes = [
        {"contracts_for": symbol, "currency": "USD", "landing_company": "svg", "product_type": "basic"},
        {"contracts_for": symbol, "currency": "USD"},
        {"contracts_for": symbol},
    ]
    said = []
    for m in shapes:
        rep = await gw.call(m)
        if "error" not in rep:
            return rep, ""
        said.append(rep["error"].get("message", str(rep["error"])))
    return None, " | ".join(dict.fromkeys(said))


async def get_ticks(gw: Gateway, symbol: str, count: int = 5000) -> Tuple[np.ndarray, np.ndarray, int]:
    rep = await gw.call({"ticks_history": symbol, "end": "latest", "count": count, "style": "ticks"})
    if "error" in rep:
        raise RuntimeError(rep["error"].get("message", str(rep["error"])))
    h = rep.get("history", {})
    prices = np.asarray(h.get("prices", []), float)
    times = np.asarray(h.get("times", []), float)
    pip_dec = rep.get("pip_size")
    if pip_dec is None:
        pip_dec = max((len(str(p).split(".")[1]) if "." in str(p) else 0) for p in h.get("prices", [0])[:200])
    return prices, times, int(pip_dec)


async def get_quote(gw: Gateway, symbol: str, ctype: str, dur: int, unit: str, barrier: str) -> dict:
    base = {"proposal": 1, "amount": PAYOUT, "basis": "payout", "contract_type": ctype, "currency": "USD",
            "duration": dur, "duration_unit": unit, "barrier": barrier}
    rep = await gw.call(dict(base, symbol=symbol))
    for wait in (2, 5, 10):                         # back off if Deriv says the request rate is too high
        if "error" not in rep or rep["error"].get("code") != "RateLimit":
            break
        await asyncio.sleep(wait)
        rep = await gw.call(dict(base, symbol=symbol))
    if "error" in rep and "underlying_symbol" in json.dumps(rep["error"]):
        rep = await gw.call(dict(base, underlying_symbol=symbol))
    if "error" in rep:
        return {"error": rep["error"].get("message", str(rep["error"]))}
    p = rep.get("proposal", {})
    try:
        return {"ask": float(p["ask_price"]), "payout": float(p.get("payout", PAYOUT))}
    except (KeyError, TypeError, ValueError):
        return {"error": f"reply had no ask_price (keys: {sorted(p)[:8]})"}


# ---------------------------------------------------------------- one symbol

async def scan_symbol(gw: Gateway, symbol: str, args) -> Tuple[List[dict], List[str]]:
    notes: List[str] = []
    cf, why = await get_contracts(gw, symbol)
    if cf is None:
        return [], [f"{symbol}: contracts_for failed ({why}). Check the code: python3 research/analysis_checker/symbols.py --grep {symbol}"]
    offers = touch_offers(cf)
    if not offers:
        kinds = sorted({str(r.get('contract_category', r.get('contract_type'))) for r in
                        cf.get("contracts_for", {}).get("available", [])})
        return [], [f"{symbol}: no touch or no-touch contracts offered. Menu: {', '.join(kinds) or 'empty'}"]
    for r in offers:
        notes.append(f"{symbol}: {r.get('contract_type')} {r.get('min_contract_duration')} to "
                     f"{r.get('max_contract_duration')}, barriers {r.get('barriers')}, "
                     f"category {r.get('barrier_category', '')}")
    if args.list_only:
        return [], notes

    prices, times, pip_dec = await get_ticks(gw, symbol)
    if len(prices) < 500:
        return [], notes + [f"{symbol}: only {len(prices)} ticks returned, too few to measure volatility"]
    rets = np.diff(np.log(prices))
    interval = float(np.median(np.diff(times))) if len(times) > 1 else 1.0
    sig_meas = float(rets.std(ddof=1))
    vol = published_vol(symbol)
    sig_pub = vol * math.sqrt(interval / YEAR_SECONDS) if vol else None
    sigma = sig_pub if (args.sigma == "published" and sig_pub) else sig_meas
    notes.append(f"{symbol}: tick every {interval:.2f}s, pip {10 ** -pip_dec:g}, per-tick sd measured "
                 f"{sig_meas * 1e4:.4f} bps" + (f", published {sig_pub * 1e4:.4f} bps" if sig_pub else "")
                 + f", using {'published' if sigma == sig_pub else 'measured'}")

    plan = plan_durations(offers, args.durations, interval)
    if not plan:
        return [], notes + [f"{symbol}: touch offered but none of the requested durations are allowed"]
    n_max = max(n for _, _, n in plan) + 1
    ext_g = simulate_max(gaussian_increments(sigma, n_max, args.paths), n_max)
    ext_b = simulate_max(bootstrap_increments(rets * (sigma / sig_meas), n_max, args.paths), n_max)

    spot = float(prices[-1])
    pip = 10 ** -pip_dec
    rows = []
    for dur, unit, n in plan:
        for k in args.ks:
            for sign in (1, -1):
                off = round_to_pip(sign * k * sigma * spot, pip)
                if off == 0:
                    continue
                b_log = math.log(1 + off / spot)
                d_sd = b_log / sigma
                row = {"symbol": symbol, "duration": f"{dur}{unit}", "ticks": n, "k_target": sign * k,
                       "barrier": offset_str(off, pip_dec), "d_sd": round(d_sd, 4),
                       "cont": cont_touch(d_sd, n), "bgk": bgk_touch(d_sd, n)}
                row["disc"], row["disc_se"] = disc_touch(ext_g, n, b_log)
                row["disc_nm1"], _ = disc_touch(ext_g, n - 1, b_log)
                row["disc_np1"], _ = disc_touch(ext_g, n + 1, b_log)
                row["boot"], _ = disc_touch(ext_b, n, b_log)
                qt = await get_quote(gw, symbol, "ONETOUCH", dur, unit, row["barrier"])
                qn = await get_quote(gw, symbol, "NOTOUCH", dur, unit, row["barrier"])
                row["touch_ask"] = qt["ask"] / qt["payout"] if "ask" in qt else None
                row["notouch_ask"] = qn["ask"] / qn["payout"] if "ask" in qn else None
                row["touch_err"], row["notouch_err"] = qt.get("error", ""), qn.get("error", "")
                if row["touch_ask"] is not None and row["notouch_ask"] is not None:
                    row["overround"] = row["touch_ask"] + row["notouch_ask"] - 1
                    row["deriv_mid"] = (row["touch_ask"] + 1 - row["notouch_ask"]) / 2
                else:
                    row["overround"] = None
                    row["deriv_mid"] = row["touch_ask"] if row["touch_ask"] is not None else (
                        1 - row["notouch_ask"] if row["notouch_ask"] is not None else None)
                row["edge_touch"] = row["disc"] - row["touch_ask"] if row["touch_ask"] is not None else None
                row["edge_notouch"] = (1 - row["disc"]) - row["notouch_ask"] if row["notouch_ask"] is not None else None
                rows.append(row)
    return rows, notes


# ---------------------------------------------------------------- report

def family_z(cells: int, alpha: float = 0.05) -> float:
    """One-sided z a single cell must clear for a family-wide error of alpha across `cells` comparisons."""
    from statistics import NormalDist
    return max(3.0, NormalDist().inv_cdf(1.0 - alpha / max(1, cells)))


def fmt(x, w=7, d=3):
    return f"{x:>{w}.{d}f}" if isinstance(x, (int, float)) and x is not None and math.isfinite(x) else f"{'-':>{w}}"


def report(symbol: str, rows: List[dict]) -> List[str]:
    out = [f"\n{symbol}", f"{'dur':>5} {'barrier':>10} {'sd':>6} {'cont':>7} {'disc':>7} {'n-1':>7} {'n+1':>7} "
                          f"{'boot':>7} {'T ask':>7} {'NT ask':>7} {'mid':>7} {'edge T':>7} {'edge NT':>7}"]
    for r in rows:
        out.append(f"{r['duration']:>5} {r['barrier']:>10} {fmt(r['d_sd'], 6, 2)} {fmt(r['cont'])} {fmt(r['disc'])} "
                   f"{fmt(r['disc_nm1'])} {fmt(r['disc_np1'])} {fmt(r['boot'])} {fmt(r['touch_ask'])} "
                   f"{fmt(r['notouch_ask'])} {fmt(r['deriv_mid'])} {fmt(r['edge_touch'])} {fmt(r['edge_notouch'])}")
        if r["touch_err"] or r["notouch_err"]:
            out.append(f"      refused: {r['touch_err'] or '-'} / {r['notouch_err'] or '-'}")
    model, mc, md = classify(rows)
    ovr = [r["overround"] for r in rows if r["overround"] is not None]
    n_cells = max(1, sum(1 for r in rows for side in ("edge_touch", "edge_notouch")
                         if r[side] is not None))
    z_bar = family_z(n_cells)
    pos = [r for r in rows for side in ("edge_touch", "edge_notouch")
           if r[side] is not None and r[side] > z_bar * r["disc_se"] + 0.002]
    best = max(((r[s], r, s) for r in rows for s in ("edge_touch", "edge_notouch") if r[s] is not None),
               default=None, key=lambda t: t[0])
    out.append(f"  quoted cells: {sum(1 for r in rows if r['deriv_mid'] is not None)} of {len(rows)}")
    if ovr:
        out.append(f"  markup (touch ask + no-touch ask - 1): mean {np.mean(ovr):.4f}, range {min(ovr):.4f} to {max(ovr):.4f}")
    out.append(f"  Deriv mid sits closer to: {model}  (mean gap to continuous {fmt(mc, 0)}, to discrete {fmt(md, 0)})")
    out.append(f"  cells with buyer's edge above {z_bar:.2f} MC standard errors "
               f"(Bonferroni over {n_cells} quoted cells): {len(pos)}")
    if ovr and best and best[0] > 0:
        out.append(f"  NOTE: an edge is only collectable if it survives the markup above "
                   f"({np.mean(ovr):.4f} of payout on average).")
    if best:
        e, r, s = best
        side = "TOUCH" if s == "edge_touch" else "NO TOUCH"
        out.append(f"  best cell: {side} {r['duration']} barrier {r['barrier']}, edge {e:+.4f} of payout")
    return out


async def main_async(args) -> int:
    gw = Gateway(url=args.gateway)
    try:
        await gw.open()
    except RuntimeError as e:
        print(e)
        return 2
    print(f"Connected to {gw.url.split('?')[0]}. Quotes only: no buy request exists in this script.")
    all_rows, lines = [], []
    try:
        for s in args.symbols:
            try:
                rows, notes = await scan_symbol(gw, s, args)
            except Exception as e:
                rows, notes = [], [f"{s}: stopped ({type(e).__name__}: {e})"]
            for n in notes:
                print(n)
            if rows:
                lines += report(s, rows)
                all_rows += rows
    finally:
        await gw.close()
    print("\n".join(lines))
    if all_rows:
        os.makedirs(DATA_DIR, exist_ok=True)
        path = os.path.join(DATA_DIR, f"touch_quote_scan_{time.strftime('%Y%m%dT%H%MZ', time.gmtime())}.csv")
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(all_rows[0].keys()))
            w.writeheader()
            w.writerows(all_rows)
        print(f"\nSaved {len(all_rows)} cells to {os.path.relpath(path)}")
        model, _, _ = classify(all_rows)
        print(f"Overall: Deriv mid sits closer to {model}.")
        try:
            from analysis_checker import trials
            trials.record("touch_quote_scan", len(all_rows))
            print(trials.line())
        except Exception:
            pass
    return 0


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Quote Deriv touch contracts and compare with tick-monitored fair value. Never buys.")
    ap.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    ap.add_argument("--durations", default=",".join(map(str, DEFAULT_TICKS)), help="tick counts, e.g. 5,7,10")
    ap.add_argument("--ks", default=",".join(map(str, DEFAULT_KS)), help="barrier distances in tick-sd")
    ap.add_argument("--sigma", choices=("published", "measured"), default="published")
    ap.add_argument("--paths", type=int, default=N_PATHS)
    ap.add_argument("--gateway", default=None, help="full wss:// url to use instead of the built-in list")
    ap.add_argument("--list-only", action="store_true", help="only print what touch contracts each symbol offers")
    a = ap.parse_args(argv)
    a.symbols = [s.strip() for s in a.symbols.split(",") if s.strip()]
    a.durations = [int(x) for x in a.durations.split(",") if x.strip()]
    a.ks = [float(x) for x in a.ks.split(",") if x.strip()]
    return a


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async(parse_args())))

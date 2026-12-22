#!/usr/bin/env python3
"""
Experiment 1: does a carry premium survive Deriv's financing, before any strategy is built.

Academic currency carry earns the interest differential using forwards at interbank rates. A retail CFD pays
the BROKER's swap, quoted as two numbers per instrument: swap long and swap short, in points. Those two
numbers contain everything needed, and the decisive quantity is not either of them on its own.

Model a broker as quoting a markup `m` either side of the true differential `X`, both in points:

    swap_long  = +X - m          you receive the differential, less the markup
    swap_short = -X - m          you pay the differential, plus the markup

Two numbers, two unknowns, so both fall straight out of the published table with no prices and no conversion
rates involved:

    X = (swap_long - swap_short) / 2        the differential the broker is pricing
    m = -(swap_long + swap_short) / 2       what the broker keeps on each side
    keep = swap_long / X                    the share of the premium the receiving side actually gets

That last number decides the experiment. When m exceeds X, BOTH sides pay and carry is structurally
impossible on that pair however the portfolio is built: there is no side that receives. When X comfortably
exceeds m, a premium survives and is worth testing properly.

    python3 research/analysis_checker/swap_audit.py                      # the verified seed table
    python3 research/analysis_checker/swap_audit.py --fetch              # scrape all 70 instruments
    python3 research/analysis_checker/swap_audit.py --table my_pairs.csv # instrument,swap_long,swap_short

The markup model is an assumption, not a measurement: it presumes the markup is symmetric around the true
differential. It is the standard retail arrangement, and the report flags where the implied differential
disagrees with the real policy-rate gap, which is how the assumption gets checked.
"""
import argparse
import os
import re
import sys
from typing import Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SPEC_URL = "https://deriv.com/trading-specifications"

# Verified from Deriv's own specification table. Columns: swap long (pts), swap short (pts), contract size,
# min spread in price units. These ten were read directly off the page; the rest need --fetch or --table.
SEED: Dict[str, Tuple[float, float, float, float]] = {
    "AUDCAD": (3.65, -9.36, 100000, 0.00017),
    "AUDCHF": (5.02, -10.81, 100000, 0.00015),
    "AUDJPY": (7.61, -14.09, 100000, 0.016),
    "AUDNZD": (4.00, -10.86, 100000, 0.00012),
    "AUDSGD": (3.55, -11.85, 100000, 0.00015),
    "AUDUSD": (-1.22, -4.30, 100000, 0.00007),
}

# Approximate policy rates, for the cross-check only. Update them; they move.
POLICY_RATE = {"AUD": 3.60, "USD": 3.75, "CAD": 2.25, "CHF": 0.00, "JPY": 0.75,
               "NZD": 2.25, "SGD": 1.60, "GBP": 4.00, "EUR": 2.00}


def split_pair(sym: str) -> Tuple[str, str]:
    s = re.sub(r"(micro|\.v|\+)$", "", sym.strip(), flags=re.I).upper()
    return s[:3], s[3:6]


def decompose(swap_long: float, swap_short: float) -> Dict:
    """The whole experiment, in three lines of arithmetic. See the module docstring."""
    X = (swap_long - swap_short) / 2.0
    m = -(swap_long + swap_short) / 2.0
    both_pay = swap_long <= 0 and swap_short <= 0
    return {"swap_long": swap_long, "swap_short": swap_short, "differential_pts": X, "markup_pts": m,
            "keep_share": (swap_long / X) if X > 0 else float("nan"),
            "both_sides_pay": both_pay,
            "receiving_side": "long" if swap_long > 0 else ("short" if swap_short > 0 else None)}


def classify(d: Dict, min_keep: float = 0.4) -> Tuple[str, str]:
    if d["both_sides_pay"]:
        return "UNVIABLE", "both sides pay: the markup exceeds the differential, so no side receives"
    if d["differential_pts"] <= 0:
        return "UNVIABLE", "no differential to harvest"
    k = d["keep_share"]
    if k >= min_keep:
        return "VIABLE", f"the {d['receiving_side']} side keeps {k * 100:.0f}% of the differential"
    if k > 0:
        return "MARGINAL", f"only {k * 100:.0f}% of the differential survives the markup"
    return "UNVIABLE", "the markup consumes the whole differential"


def policy_gap(sym: str) -> Optional[float]:
    """Real policy-rate gap in percent a year, base minus quote, for the cross-check."""
    b, q = split_pair(sym)
    if b in POLICY_RATE and q in POLICY_RATE:
        return POLICY_RATE[b] - POLICY_RATE[q]
    return None


def annualise(d: Dict, point_size: float, contract_size: float, base_usd: float, quote_usd: float) -> Dict:
    """Financing as a percent of notional per year, both sides.

    Deriv's own formula: swap = lots x contract_size x point_size x swap_rate x (quote currency into USD).
    Notional in USD is contract_size x (base currency into USD)."""
    notional = contract_size * base_usd
    if notional <= 0:
        return {}
    per_night = lambda r: contract_size * point_size * r * quote_usd
    return {"long_pct_yr": per_night(d["swap_long"]) / notional * 365 * 100,
            "short_pct_yr": per_night(d["swap_short"]) / notional * 365 * 100,
            "differential_pct_yr": per_night(d["differential_pts"]) / notional * 365 * 100,
            "markup_pct_yr": per_night(d["markup_pts"]) / notional * 365 * 100,
            "notional_usd": notional}


PIP = {"JPY": 0.001, "DEFAULT": 0.00001}      # Deriv quotes JPY crosses to 3 decimals, most others to 5


def fetch_prices(symbols: Sequence[str], pages: int = 1) -> Dict[str, Dict]:
    """Spot levels from Deriv's own tick feed, so the annualised figures use live prices.

    Needs the base and the quote currency against USD to turn a swap in points into a percent of notional.
    Both come from the same feed: frxAUDUSD gives base/USD, frxUSDJPY inverted gives quote/USD."""
    from analysis_checker import tick_scalp as ts
    cache: Dict[str, float] = {}

    def spot(a: str, b: str) -> Optional[float]:
        """a/b, from whichever direction Deriv quotes it."""
        if a == b:
            return 1.0
        for sym, inv in ((f"frx{a}{b}", False), (f"frx{b}{a}", True)):
            if sym in cache:
                return (1.0 / cache[sym]) if inv else cache[sym]
            try:
                v = float(ts.load_ticks(sym, pages)["p"][-1])
            except Exception:
                continue
            cache[sym] = v
            return (1.0 / v) if inv else v
        return None

    out: Dict[str, Dict] = {}
    for sym in symbols:
        b, q = split_pair(sym)
        if len(q) != 3:
            continue
        base_usd, quote_usd = spot(b, "USD"), spot(q, "USD")
        if not base_usd or not quote_usd:
            continue
        out[sym] = {"point_size": PIP.get(q, PIP["DEFAULT"]), "base_usd": base_usd, "quote_usd": quote_usd}
    return out


def audit(table: Dict[str, Tuple[float, float, float, float]], prices: Optional[Dict] = None,
          min_keep: float = 0.4) -> List[Dict]:
    rows = []
    for sym, (sl, ss, csize, spread) in sorted(table.items()):
        d = decompose(sl, ss)
        d["symbol"] = sym
        d["contract_size"] = csize
        d["min_spread"] = spread
        d["verdict"], d["why"] = classify(d, min_keep)
        d["policy_gap_pct"] = policy_gap(sym)
        if prices and sym in prices:
            p = prices[sym]
            d.update(annualise(d, p["point_size"], csize, p["base_usd"], p["quote_usd"]))
            if d.get("differential_pct_yr") and d["policy_gap_pct"] is not None:
                d["implied_vs_policy"] = d["differential_pct_yr"] - d["policy_gap_pct"]
        rows.append(d)
    return rows


def format_audit(rows: List[Dict], min_keep: float = 0.4) -> str:
    L = ["DERIV SWAP AUDIT   experiment 1: is there a carry premium to harvest at all",
         "", "Swap long and swap short are the published figures. The differential and the markup are solved",
         "from them: X = (long - short)/2 and m = -(long + short)/2, both in points. 'keeps' is the share of",
         "the differential the receiving side actually gets.", "",
         "pair       swap long  swap short  differential  markup   keeps  verdict"]
    for r in rows:
        k = f"{r['keep_share'] * 100:>5.0f}%" if r["keep_share"] == r["keep_share"] else "    -"
        L.append(f"{r['symbol']:<10} {r['swap_long']:>9.2f}  {r['swap_short']:>10.2f}  "
                 f"{r['differential_pts']:>12.2f}  {r['markup_pts']:>6.2f}  {k}  {r['verdict']}")
    for v in ("VIABLE", "MARGINAL", "UNVIABLE"):
        hit = [r for r in rows if r["verdict"] == v]
        if hit:
            L += ["", f"{v} ({len(hit)}):"] + [f"  {r['symbol']:<10} {r['why']}" for r in hit]
    if any("long_pct_yr" in r for r in rows):
        L += ["", "ANNUALISED FINANCING (percent of notional per year)",
              "pair       long     short   implied diff   policy gap   difference"]
        for r in rows:
            if "long_pct_yr" not in r:
                continue
            pg = f"{r['policy_gap_pct']:+.2f}%" if r.get("policy_gap_pct") is not None else "      -"
            dv = f"{r['implied_vs_policy']:+.2f}%" if r.get("implied_vs_policy") is not None else "      -"
            L.append(f"{r['symbol']:<10} {r['long_pct_yr']:>+6.2f}%  {r['short_pct_yr']:>+6.2f}%  "
                     f"{r['differential_pct_yr']:>+12.2f}%  {pg:>10}  {dv:>11}")
        mk = [r["markup_pct_yr"] for r in rows if "markup_pct_yr" in r]
        if mk:
            L += ["", f"The markup in comparable units: {min(mk):.2f}% to {max(mk):.2f}% a year across these pairs.",
                  f"So the rule is simply this: you RECEIVE (differential - {sum(mk) / len(mk):.2f}%) on the paying side",
                  f"and PAY (differential + {sum(mk) / len(mk):.2f}%) on the other. Carry survives only where the",
                  "interest differential comfortably exceeds that, which means only against a near-zero-rate currency."]
        L += ["", "'difference' checks the markup model: the implied differential should sit near the real policy-rate",
              "gap. A large disagreement means either the policy rates in POLICY_RATE are stale or the symmetric",
              "markup assumption is wrong for that pair. Fix the rates before doubting the model."]
    good = [r for r in rows if r["verdict"] == "VIABLE"]
    L += ["", "VERDICT ON EXPERIMENT 1:"]
    if not good:
        L += ["  No pair in this table leaves a harvestable premium. Carry is structurally unavailable here, and",
              "  no portfolio construction, rebalancing schedule or factor combination recovers it. Close the",
              "  cross-sectional carry experiment before writing any of it."]
    else:
        L += [f"  {len(good)} of {len(rows)} pairs leave a premium on one side: "
              + ", ".join(f"{r['symbol']} ({r['receiving_side']})" for r in good),
              "  Carry is worth testing on these, and only these. Next: whether the premium survives the spread at",
              "  the rebalancing frequency, and whether the crash risk that comes with it is survivable at your size.",
              "  A positive carry is payment for taking a known tail risk, not a free return."]
    L += ["", "Swap is charged per night held, and one weekday carries a triple charge for the weekend. A strategy",
          "that closes before the rollover earns none of this; a strategy that holds through it pays or receives",
          "three times on that day. Confirm the triple-swap weekday before sizing anything on these numbers."]
    return "\n".join(L)


# ---------------------------------------------------------------- data in

def parse_table(path: str) -> Dict[str, Tuple[float, float, float, float]]:
    """`instrument,swap_long,swap_short[,contract_size[,min_spread]]` per line. Pasted rows work too."""
    out: Dict[str, Tuple[float, float, float, float]] = {}
    with open(path) as f:
        for ln in f:
            parts = [x.strip() for x in re.split(r"[,\t|]+", ln.strip()) if x.strip()]
            if len(parts) < 3 or not re.match(r"^[A-Za-z]{6}", parts[0]):
                continue
            try:
                nums = [float(x.replace("%", "")) for x in parts[1:]]
            except ValueError:
                continue
            out[parts[0].upper()] = (nums[0], nums[1], nums[2] if len(nums) > 2 else 100000.0,
                                     nums[3] if len(nums) > 3 else float("nan"))
    if not out:
        raise SystemExit(f"No usable rows in {path}. Each line needs instrument,swap_long,swap_short")
    return out


def fetch_spec(url: str = SPEC_URL, timeout: int = 30) -> Dict[str, Tuple[float, float, float, float]]:
    """Scrapes the published specification table.

    The page paginates ten rows at a time, so this looks for the whole instrument list in the embedded JSON
    first and falls back to the visible rows. If it comes back with only a handful, use --table instead and
    page through the site by hand; that is tedious but certain."""
    import json
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace")
    out: Dict[str, Tuple[float, float, float, float]] = {}
    for blob in re.findall(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', html, re.S):
        try:
            data = json.loads(blob)
        except Exception:
            continue
        stack = [data]
        while stack:
            cur = stack.pop()
            if isinstance(cur, dict):
                keys = {k.lower().replace(" ", "_").replace("(", "").replace(")", ""): k for k in cur}
                name = next((cur[keys[k]] for k in ("instrument", "symbol", "name") if k in keys), None)
                sl = next((cur[keys[k]] for k in keys if "swap_long" in k), None)
                ss = next((cur[keys[k]] for k in keys if "swap_short" in k), None)
                if isinstance(name, str) and sl is not None and ss is not None:
                    try:
                        cs = next((float(cur[keys[k]]) for k in keys if "contract" in k), 100000.0)
                        out[name.upper()] = (float(sl), float(ss), cs, float("nan"))
                    except (TypeError, ValueError):
                        pass
                stack.extend(cur.values())
            elif isinstance(cur, list):
                stack.extend(cur)
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--table", default=None, help="instrument,swap_long,swap_short per line")
    ap.add_argument("--fetch", action="store_true", help="scrape deriv.com/trading-specifications")
    ap.add_argument("--prices", action="store_true",
                    help="fetch spot levels from Deriv to annualise the figures into percent a year")
    ap.add_argument("--min-keep", type=float, default=0.4,
                    help="share of the differential that must survive for a pair to count as viable")
    a = ap.parse_args(argv)
    table = dict(SEED)
    if a.table:
        table = parse_table(a.table)
    elif a.fetch:
        print(f"fetching {SPEC_URL} ...", flush=True)
        got = fetch_spec()
        print(f"  found {len(got)} instruments with swap figures", flush=True)
        if len(got) < len(SEED):
            print("  that is fewer than the verified seed table, so the scrape did not get the full list.\n"
                  "  Using the seed table. Page through the site and use --table for the rest.", flush=True)
        else:
            table = got
    prices = None
    if a.prices:
        print("fetching spot levels from Deriv ...", flush=True)
        prices = fetch_prices(list(table))
        print(f"  got {len(prices)} of {len(table)}", flush=True)
    print()
    print(format_audit(audit(table, prices, a.min_keep), a.min_keep))


if __name__ == "__main__":
    main()

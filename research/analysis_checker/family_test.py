#!/usr/bin/env python3
"""Force ONE setup across a family of symbols with identical plan geometry, and judge the
result against the family-wide significance bar rather than a single-test bar.

Why this exists. A scan that reports whichever setup happens to be live cannot distinguish
an edge from the luckiest cell in a grid. Deriv's volatility indices are one generator at
different volatility scalings, so a setup with a real mechanism should appear across the
siblings. One sibling lighting up while the rest show nothing is what noise looks like.

The bar moves with the size of the grid. Searching k cells and keeping the best needs
roughly z = Phi^-1(1 - 0.05 / (2k)); at 144 cells that is about 3.4, not 2.

    python3 research/analysis_checker/family_test.py BOS 900
    python3 research/analysis_checker/family_test.py FVG 900 R_10 R_25 R_50
    python3 research/analysis_checker/family_test.py BOS 900 --cells 144
"""
import json
import math
import sys
import urllib.error
import urllib.request

URL = "https://pedbupgjxlcumidwoktc.supabase.co/functions/v1/timi-analysis"

VOL_FAMILY = ["R_10", "R_25", "R_50", "R_75", "R_100"]


def family_bar(cells: int) -> float:
    """One-sided Bonferroni z for keeping the best of `cells` tests at 0.05 overall.

    One-sided because the only finding we would act on is a setup BEATING random. A setup
    losing to random by a surprising amount is not a tradable discovery, so spending half
    the alpha on that tail would raise the bar for no reason. This matches the family bars
    used elsewhere in TIMI: 150 cells -> 3.40, 300 cells -> 3.59.
    """
    if cells <= 1:
        return 1.645
    p = 0.05 / float(cells)
    # Acklam-style inverse normal, accurate to ~1e-9 over the range we use.
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    dd = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
          3.754408661907416e+00]
    if p < 0.02425:
        q = math.sqrt(-2 * math.log(p))
        z = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
            ((((dd[0] * q + dd[1]) * q + dd[2]) * q + dd[3]) * q + 1)
    else:
        q = p - 0.5
        r = q * q
        z = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
            (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)
    return abs(z)


def ask(symbol: str, gran: int, setup: str, timeout: int = 120):
    body = json.dumps({"symbol": symbol, "granularity": gran,
                       "count": 5000, "setup": setup}).encode()
    req = urllib.request.Request(URL, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r), None
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:                      # noqa: BLE001 - any transport problem
        return None, type(e).__name__


def main() -> None:
    args = [a for a in sys.argv[1:]]
    cells = 144
    if "--cells" in args:
        i = args.index("--cells")
        cells = int(args[i + 1])
        del args[i:i + 2]
    setup = args[0] if args else "BOS"
    gran = int(args[1]) if len(args) > 1 and args[1].isdigit() else 900
    syms = args[2:] or VOL_FAMILY

    bar = family_bar(cells)
    print(f"\nsetup {setup}  ·  granularity {gran}s  ·  family bar z={bar:.2f} "
          f"for {cells} cells (one-sided)\n")
    head = (f"{'symbol':<11} {'bar/spd':>8} {'n':>6} {'stopATR':>8} {'edge(R)':>9} "
            f"{'floor(R)':>9} {'t':>6} {'clears':>7}")
    print(head)
    print("-" * len(head))

    rows = []
    for sym in syms:
        d, err = ask(sym, gran, setup)
        if err:
            print(f"{sym:<11} {err}")
            continue
        if d.get("error"):
            print(f"{sym:<11} {str(d['error'])[:60]}")
            continue
        f = d.get("family")
        bs = d.get("bar_spreads")
        bss = f"{bs:.1f}" if isinstance(bs, (int, float)) else "-"
        if not f or not (f.get("measured") or {}).get("enough"):
            n = (f.get("measured") or {}).get("n", 0) if f else 0
            print(f"{sym:<11} {bss:>8} {n:>6}   too few cases of {setup}")
            continue
        t = f.get("edge_t")
        clears = "yes" if isinstance(t, (int, float)) and abs(t) >= bar and t > 0 else "no"
        print(f"{sym:<11} {bss:>8} {f['measured']['n']:>6} {f['stop_atr']:>8.2f} "
              f"{f['edge_R']:>9.3f} {f['floor_R']:>9.3f} {t:>6.2f} {clears:>7}")
        rows.append((sym, f['edge_R'], t, f['measured']['n']))

    if rows:
        pos = [r for r in rows if r[1] > 0]
        print(f"\n{len(pos)} of {len(rows)} siblings positive; "
              f"{sum(1 for r in rows if r[2] >= bar)} clear the family bar.")
        print("A setup with a real mechanism should appear across the family. One sibling")
        print("alone, with the rest at zero, is the shape of noise and not of an edge.\n")


if __name__ == "__main__":
    main()

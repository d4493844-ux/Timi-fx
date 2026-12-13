#!/usr/bin/env python3
"""Scan Deriv symbols for a live trade plan, and report whether each timeframe is even
viable for the spread.

The single most useful column is `bar/spd`: one bar's typical range measured in spreads.
Below about 10 the 10-spread stop floor binds, which means the stop is being set by what
Deriv charges rather than by where price went, and no entry rule can rescue that. Pick the
granularity from this column first, then look at setups.

    python3 research/analysis_checker/scan_plans.py            # 900s, default symbols
    python3 research/analysis_checker/scan_plans.py 3600
    python3 research/analysis_checker/scan_plans.py 900 R_100 R_75 BOOM1000
"""
import json
import sys
import urllib.error
import urllib.request

URL = "https://pedbupgjxlcumidwoktc.supabase.co/functions/v1/timi-analysis"

DEFAULT = ["BOOM500", "BOOM1000", "CRASH500", "CRASH1000",
           "R_100", "R_75", "R_50", "R_25", "R_10"]


def ask(symbol: str, gran: int, timeout: int = 90):
    body = json.dumps({"symbol": symbol, "granularity": gran, "count": 5000}).encode()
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
    args = sys.argv[1:]
    gran = int(args[0]) if args and args[0].isdigit() else 900
    syms = args[1:] if args and args[0].isdigit() else (args or DEFAULT)
    if not syms:
        syms = DEFAULT

    print(f"\ngranularity {gran}s\n")
    head = (f"{'symbol':<11} {'bar/spd':>8} {'setup':<7} {'n':>5} "
            f"{'edge(R)':>9} {'floor(R)':>9} {'t':>6} {'gr':>3}  verdict")
    print(head)
    print("-" * len(head))

    for sym in syms:
        d, err = ask(sym, gran)
        if err:
            print(f"{sym:<11} {err}")
            continue
        if d.get("error"):
            print(f"{sym:<11} {str(d['error'])[:60]}")
            continue

        bs = d.get("bar_spreads")
        bss = f"{bs:.1f}" if isinstance(bs, (int, float)) else "-"
        # Flag the timeframe itself before saying anything about setups.
        flag = "" if (isinstance(bs, (int, float)) and bs >= 10) else "  << spread floor binds"

        p = d.get("plan")
        if not p:
            ls = d.get("last_setup")
            note = (f"no live setup (last {ls['kind']} {ls['age_bars']}b ago)"
                    if ls else "no structure events")
            print(f"{sym:<11} {bss:>8} {'-':<7} {'-':>5} {'-':>9} {'-':>9} "
                  f"{'-':>6} {'-':>3}  {note}{flag}")
            continue

        m = p.get("measured") or {}
        n = m.get("n", 0)

        def fmt(v, w, nd=3):
            return f"{v:>{w}.{nd}f}" if isinstance(v, (int, float)) else f"{'-':>{w}}"

        # edge over random is the only honest column here: absolute expectancy carries the
        # time-stop artifact, which the random baseline carries identically.
        print(f"{sym:<11} {bss:>8} {p['setup']:<7} {n:>5} "
              f"{fmt(p.get('edge_R'), 9)} {fmt(p.get('floor_R'), 9)} "
              f"{fmt(p.get('edge_t'), 6, 2)} {p['grade']:>3}  {p['verdict'][:62]}{flag}")

    print("\nbar/spd under 10 means the stop floor, not the chart, is setting the stop.")
    print("edge(R) is the setup MINUS the same plan entered at random. Absolute expectancy")
    print("  is inflated by the time stop, which truncates losers; the random baseline")
    print("  carries the same inflation, so only the difference says anything.")
    print("floor(R) is 1.96 standard errors: the smallest edge this sample could have seen.")
    print("An edge below its floor is not a small edge, it is an unmeasured one.\n")


if __name__ == "__main__":
    main()

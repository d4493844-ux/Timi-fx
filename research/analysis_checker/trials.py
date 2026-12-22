"""Lifetime trial counter.

Every rule, variant or group we test is one more lottery ticket. Test 100 rules at p <= 0.05 and about 5 look
"significant" by luck alone, so the honest question is never "did this one pass" but "how many did we try in total".

This keeps a plain ledger on disk. Each test run adds its number of variants. Reports print the running total
and how many lucky passes that many tries would produce at p <= 0.05.

    python3 research/analysis_checker/trials.py show
    python3 research/analysis_checker/trials.py add "edge study 2026-10" 155

Ledger file: ~/.timi_trials.json, or the path in TIMI_TRIAL_LOG. Set TIMI_TRIAL_LOG=off to switch it off.
"""
import json
import os
import sys
import time
from typing import Dict, List, Optional

DEFAULT_PATH = os.path.join(os.path.expanduser("~"), ".timi_trials.json")


def path() -> Optional[str]:
    p = os.environ.get("TIMI_TRIAL_LOG", DEFAULT_PATH)
    return None if p.lower() == "off" else p


def load() -> List[Dict]:
    p = path()
    if not p:
        return []
    try:
        with open(p) as f:
            data = json.load(f)
        return [e for e in data if isinstance(e, dict) and isinstance(e.get("n"), int)]
    except Exception:
        return []


def record(tag: str, n: int) -> int:
    """Adds n variants under `tag` and returns the lifetime total. Never raises: a broken ledger must not stop a test."""
    p = path()
    if not p or n <= 0:
        return total()
    entries = load()
    entries.append({"t": int(time.time()), "tag": str(tag)[:60], "n": int(n)})
    try:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            json.dump(entries, f)
        os.replace(tmp, p)
    except Exception:
        pass
    return sum(e["n"] for e in entries)


def total() -> int:
    return sum(e["n"] for e in load())


def by_tag() -> Dict[str, int]:
    out: Dict[str, int] = {}
    for e in load():
        out[e["tag"]] = out.get(e["tag"], 0) + e["n"]
    return out


def line(alpha: float = 0.05) -> str:
    """One report line: the lifetime count and the number of passes luck alone would give."""
    n = total()
    if n == 0:
        return "Lifetime variants tested: none recorded yet."
    return (f"Lifetime variants tested: {n}. At p <= {alpha:g}, about {n * alpha:.0f} of them would pass by luck alone, "
            f"so a single CLEARED result must be re-checked on fresh data before any money is risked.")


def show() -> str:
    rows = by_tag()
    if not rows:
        return "No trials recorded. Use: trials.py add \"what was tested\" COUNT"
    lines = ["LIFETIME TRIAL LEDGER", ""]
    for tag, n in sorted(rows.items(), key=lambda kv: -kv[1]):
        lines.append(f"  {n:>7}  {tag}")
    lines += ["", line()]
    return "\n".join(lines)


def main(argv=None) -> None:
    a = list(sys.argv[1:] if argv is None else argv)
    if a and a[0] == "add" and len(a) == 3 and a[2].isdigit():
        record(a[1], int(a[2]))
        print(show())
    elif a and a[0] == "show":
        print(show())
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()

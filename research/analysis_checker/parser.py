"""
Reads the analysis template (see TEMPLATE.md) into a Setup.

Anything it has to guess goes into setup.assumptions and is shown back to the user.
Anything that makes the setup impossible goes into setup.errors and stops the check.
Anything it cannot test goes into setup.warnings.
"""
import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .candles import TF_SECONDS

COST_PIPS = {"EURUSD": 1.0, "GBPUSD": 1.2, "USDJPY": 1.2, "AUDUSD": 1.3, "USDCAD": 1.5,
             "USDCHF": 1.5, "NZDUSD": 1.6, "EURGBP": 1.5, "EURJPY": 1.6, "GBPJPY": 2.0,
             "AUDJPY": 2.0, "XAUUSD": 3.0, "XAGUSD": 3.0}
DEFAULT_COST_PIPS = 2.0
KEYS = ["PAIR", "TIMEFRAME", "SIDE", "ENTRY", "STOP", "TARGET", "VALID_FOR", "TREND", "MOMENTUM",
        "STRUCTURE", "VOLATILITY", "EVENT", "OTHER", "CONFIDENCE", "INVALIDATED_IF"]


@dataclass
class Setup:
    pair: str = ""
    tf: str = ""
    side: int = 0                     # +1 buy, -1 sell
    entry: Optional[float] = None
    stop: Optional[float] = None
    target: Optional[float] = None
    valid_hours: Optional[float] = None
    trend: Optional[Dict] = None      # {"kind": "ema", "n": 50, "dir": +1}
    momentum: Optional[Dict] = None   # {"kind": "rsi", "n": 14, "level": 50, "dir": +1}
    structure: Optional[Dict] = None  # {"kind": "breakout_high"|"breakout_low"|"pullback", "n": 20}
    volatility: Optional[Dict] = None  # {"kind": "atr", "n": 14, "dir": +1 expanding / -1 contracting}
    event: str = ""
    other: str = ""
    confidence: str = ""
    invalidated_if: str = ""
    stop_distance: Optional[float] = None
    target_distance: Optional[float] = None
    valid_bars: int = 0
    pip: float = 0.0001
    cost_pips: float = DEFAULT_COST_PIPS
    assumptions: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def _clean(v: str) -> str:
    """Blank out untouched template placeholders such as '(15M, 1H, 4H or 1D)'."""
    v = v.strip()
    if v.startswith("(") and v.endswith(")"):
        inner = v[1:-1].strip()
        if not inner or re.search(r"\bor\b|,|\|", inner):
            return ""
        return inner
    if re.search(r"\bor\b|\|", v) and v.upper().split()[0] in ("BUY", "SELL", "MARKET"):
        return ""
    return v


def split_fields(text: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Za-z_]+)\s*:\s*(.*)$", line)
        if m and m.group(1).upper() in KEYS:
            fields[m.group(1).upper()] = _clean(m.group(2))
    return fields


def _num(s: str) -> Optional[float]:
    s = s.replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def parse_valid_hours(s: str) -> Optional[float]:
    t = s.lower().strip()
    if not t:
        return None
    if re.search(r"half an? hour|30 ?min", t) and not re.search(r"\d+\s*h", t):
        return 0.5
    m = re.search(r"(\d+(?:\.\d+)?)\s*(minutes?|mins?|m\b)", t)
    if m:
        return float(m.group(1)) / 60.0
    m = re.search(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h\b)", t)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*(days?|d\b)", t)
    if m:
        return float(m.group(1)) * 24
    if re.search(r"\b(an|one|a)\s+hour", t):
        return 1.0
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", t)
    return float(m.group(1)) if m else None


def _parse_tf(s: str) -> str:
    t = s.upper().replace(" ", "")
    table = {"M15": "15M", "15MIN": "15M", "15": "15M", "H1": "1H", "60M": "1H", "H4": "4H",
             "D1": "1D", "D": "1D", "DAILY": "1D"}
    t = table.get(t, t)
    return t if t in TF_SECONDS else ""


def parse_template(text: str) -> Setup:
    f = split_fields(text)
    s = Setup()

    # pair
    pair = re.sub(r"[^A-Z]", "", f.get("PAIR", "").upper().replace("FRX", ""))
    if len(pair) != 6:
        s.errors.append("PAIR is missing or not a 6 letter pair like EURUSD.")
    s.pair = pair
    s.pip = 0.01 if "JPY" in pair else (0.1 if pair == "XAUUSD" else 0.0001)
    s.cost_pips = COST_PIPS.get(pair, DEFAULT_COST_PIPS)

    # timeframe
    s.tf = _parse_tf(f.get("TIMEFRAME", ""))
    if not s.tf:
        s.errors.append("TIMEFRAME must be one of 15M, 1H, 4H, 1D.")

    # side
    side = f.get("SIDE", "").upper()
    if side.startswith(("BUY", "LONG")):
        s.side = 1
    elif side.startswith(("SELL", "SHORT")):
        s.side = -1
    else:
        s.errors.append("SIDE must be BUY or SELL.")

    # prices
    s.entry = _num(f.get("ENTRY", ""))
    s.stop = _num(f.get("STOP", ""))
    s.target = _num(f.get("TARGET", ""))
    if s.entry is None:
        s.errors.append("ENTRY must be a price. The checker needs it to turn your stop and target into distances.")
    if s.stop is None:
        s.errors.append("STOP must be a price.")
    if s.side and s.entry is not None and s.stop is not None:
        if s.side * (s.entry - s.stop) <= 0:
            where = "below" if s.side > 0 else "above"
            s.errors.append(f"For a {'BUY' if s.side > 0 else 'SELL'} the stop must be {where} the entry. "
                            f"You gave entry {s.entry} and stop {s.stop}.")
        else:
            s.stop_distance = abs(s.entry - s.stop)
    if s.side and s.entry is not None and s.target is not None:
        if s.side * (s.target - s.entry) <= 0:
            where = "above" if s.side > 0 else "below"
            s.errors.append(f"For a {'BUY' if s.side > 0 else 'SELL'} the target must be {where} the entry.")
        else:
            s.target_distance = abs(s.target - s.entry)
    if s.target is None and s.stop_distance:
        s.target_distance = 2.0 * s.stop_distance
        s.assumptions.append("TARGET was blank, so a target of 2 times the stop distance was used.")

    # time limit
    s.valid_hours = parse_valid_hours(f.get("VALID_FOR", ""))
    if s.valid_hours is None:
        s.errors.append("VALID_FOR must say how long the idea can run, for example 1 or 'an hour' or '90 minutes'.")
    elif s.tf:
        s.valid_bars = max(1, math.ceil(s.valid_hours * 3600 / TF_SECONDS[s.tf] - 1e-9))
        if s.valid_bars * TF_SECONDS[s.tf] / 3600 > s.valid_hours + 1e-9:
            s.assumptions.append(f"{s.valid_hours:g} hours was rounded up to {s.valid_bars} bar(s) of {s.tf}.")

    default_dir = s.side or 1
    _parse_trend(f.get("TREND", ""), s, default_dir)
    _parse_momentum(f.get("MOMENTUM", ""), s, default_dir)
    _parse_structure(f.get("STRUCTURE", ""), s)
    _parse_volatility(f.get("VOLATILITY", ""), s)
    s.event, s.other = f.get("EVENT", ""), f.get("OTHER", "")
    s.confidence, s.invalidated_if = f.get("CONFIDENCE", ""), f.get("INVALIDATED_IF", "")
    if s.event:
        s.warnings.append("EVENT is saved but cannot be tested.")
    if s.other:
        s.warnings.append("OTHER is saved but cannot be tested.")
    if not any([s.trend, s.momentum, s.structure, s.volatility]) and not s.errors:
        s.errors.append("No testable condition found. Fill in at least one of TREND, MOMENTUM, STRUCTURE, VOLATILITY.")
    return s


def _is_none(v: str) -> bool:
    return v.strip().lower() in ("", "none", "n/a", "na", "-")


def _dir_word(t: str):
    if re.search(r"\babove\b|\bover\b|\bbull|\bup\b|>", t):
        return 1
    if re.search(r"\bbelow\b|\bunder\b|\bbear|\bdown\b|<", t):
        return -1
    return None


def _parse_trend(v: str, s: Setup, default_dir: int) -> None:
    if _is_none(v):
        return
    t = v.lower()
    if "ema" not in t:
        s.warnings.append(f"TREND '{v}' not understood. Use 'above EMA(50)' or 'below EMA(50)'. Skipped.")
        return
    m = re.search(r"ema\s*\(?\s*(\d+)\s*\)?", t)
    n = int(m.group(1)) if m else 50
    d = _dir_word(t)
    if not m:
        s.assumptions.append("TREND had no EMA period, so EMA(50) was used.")
    if d is None:
        d = default_dir
        s.assumptions.append(f"TREND had no direction, so price {'above' if d > 0 else 'below'} EMA({n}) was used to match your side.")
    s.trend = {"kind": "ema", "n": n, "dir": d}


def _parse_momentum(v: str, s: Setup, default_dir: int) -> None:
    if _is_none(v):
        return
    t = v.lower()
    if "rsi" not in t:
        s.warnings.append(f"MOMENTUM '{v}' not understood. Use 'RSI(14) above 50'. Skipped.")
        return
    m = re.search(r"rsi\s*\(?\s*(\d+)\s*\)?", t)
    n = int(m.group(1)) if m else 14
    rest = t[m.end():] if m else t.replace("rsi", "")
    lvl = re.search(r"(\d+(?:\.\d+)?)", rest)
    level = float(lvl.group(1)) if lvl else 50.0
    d = _dir_word(t)
    notes = []
    if not m:
        notes.append("period 14")
    if d is None:
        d = default_dir
        notes.append("direction to match your side")
    if not lvl:
        notes.append("level 50")
    if notes:
        s.assumptions.append(f"MOMENTUM was read as RSI({n}) {'above' if d > 0 else 'below'} {level:g} "
                             f"(assumed: {', '.join(notes)}).")
    s.momentum = {"kind": "rsi", "n": n, "level": level, "dir": d}


def _parse_structure(v: str, s: Setup) -> None:
    if _is_none(v):
        return
    t = v.lower()
    num = re.search(r"(\d+)", t)
    if "breakout" in t or "break" in t:
        if "high" in t or "up" in t:
            kind = "breakout_high"
        elif "low" in t or "down" in t:
            kind = "breakout_low"
        else:
            kind = "breakout_high" if (s.side or 1) > 0 else "breakout_low"
            s.assumptions.append(f"STRUCTURE breakout had no high or low, so a breakout in your trade direction was used.")
        n = int(num.group(1)) if num else 20
        if not num:
            s.assumptions.append("STRUCTURE breakout had no bar count, so 20 bars was used.")
        s.structure = {"kind": kind, "n": n}
    elif "pullback" in t or "pull back" in t:
        n = int(num.group(1)) if num else 20
        if not num:
            s.assumptions.append("STRUCTURE pullback had no EMA period, so EMA(20) was used.")
        s.structure = {"kind": "pullback", "n": n}
    else:
        s.warnings.append(f"STRUCTURE '{v}' cannot be tested yet (needs levels). Skipped.")


def _parse_volatility(v: str, s: Setup) -> None:
    if _is_none(v):
        return
    t = v.lower()
    if "atr" not in t:
        s.warnings.append(f"VOLATILITY '{v}' not understood. Use 'ATR(14) expanding' or 'ATR(14) contracting'. Skipped.")
        return
    m = re.search(r"atr\s*\(?\s*(\d+)\s*\)?", t)
    n = int(m.group(1)) if m else 14
    if re.search(r"expand|rising|increas|higher", t):
        d = 1
    elif re.search(r"contract|falling|decreas|lower|shrink", t):
        d = -1
    else:
        s.warnings.append("VOLATILITY needs 'expanding' or 'contracting'. Skipped.")
        return
    s.volatility = {"kind": "atr", "n": n, "dir": d}

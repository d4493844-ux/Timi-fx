#!/usr/bin/env python3
"""
Telegram bot for the analysis checker. Runs on your VPS or Cloud Shell, uses no Supabase.

  export TIMI_BOT_TOKEN="123:abc"            # from @BotFather, a NEW bot is cleaner than the signals bot
  export TIMI_ALLOWED_CHAT_IDS="123456789"   # comma separated; send /id to the bot to find yours
  pip3 install --user numpy websockets
  python3 research/analysis_checker/bot.py

Send /template to get the blank form, fill it in, send it back. Only chat ids in the allowed list
get a check; everyone else only gets their own id back.
"""
import json
import os
import sys
import time
import urllib.request
from typing import Callable, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import check, signal_bridge  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_BLOCK = """PAIR:
TIMEFRAME:          (15M, 1H, 4H or 1D)
SIDE:               (BUY or SELL)
ENTRY:              (a price)
STOP:
TARGET:
VALID_FOR:          (hours, for example 1 or 'an hour')

TREND:              (above EMA(n), below EMA(n), or NONE)
MOMENTUM:           (RSI(n) above x, RSI(n) below x, or NONE)
STRUCTURE:          (breakout of n-bar high, breakout of n-bar low, pullback to EMA(n), or NONE)
VOLATILITY:         (ATR(14) expanding, ATR(14) contracting, or NONE)

EVENT:
OTHER:
CONFIDENCE:
INVALIDATED_IF:"""
HELP = ("I test a trade idea against past candles.\n\n"
        "/template  sends the blank form\n/id  shows your chat id\n\n"
        "Forward or paste a TIMI SIGNAL message and I check its stop, target and hold time against past candles "
        "and the saved replay record. Add this bot as admin of the signals channel and it checks every signal "
        "by itself.\n\n"
        "Fill the form in and send it back. I will tell you how that setup did in history "
        "against random entries, and what I think of the pair myself.")


class Telegram:
    def __init__(self, token: str):
        self.base = f"https://api.telegram.org/bot{token}/"

    def call(self, method: str, payload: dict, timeout: int = 70) -> dict:
        req = urllib.request.Request(self.base + method, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())


def chunks(text: str, limit: int = 3900) -> List[str]:
    out, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit and cur:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    return out + [cur.rstrip("\n")]


def handle(text: str, chat_id: int, allowed: set, run_check: Callable[[str], str],
           run_signal: Optional[Callable[[str], Optional[str]]] = None) -> List[str]:
    """Pure function: message in, list of replies out. Easy to test."""
    t = (text or "").strip()
    low = t.lower()
    if low.startswith("/id"):
        return [f"Your chat id is {chat_id}"]
    if chat_id not in allowed:
        return [f"Not allowed. Ask the owner to add chat id {chat_id}."]
    if low.startswith(("/start", "/help")):
        return [HELP]
    if low.startswith("/template"):
        return [TEMPLATE_BLOCK]
    run_signal = run_signal or signal_bridge.check_message
    if "timi signal" in low:
        try:
            out = run_signal(t)
        except Exception as e:
            return [f"Something failed while checking the signal: {e}"]
        return chunks(out) if out else ["I could not read that signal (needs symbol, action, SL, TP and hold)."]
    if "pair:" in low:
        try:
            return chunks(run_check(t))
        except Exception as e:  # never crash the bot on one bad message
            return [f"Something failed while checking: {e}"]
    return ["Send /template for the form, or paste a filled one."]


def run(token: str, allowed: set, run_check: Optional[Callable[[str], str]] = None, api=None,
        max_loops: Optional[int] = None) -> None:
    api = api or Telegram(token)
    run_check = run_check or (lambda text: check.check_text(text))
    offset, loops = 0, 0
    print("Bot running. Allowed chats:", sorted(allowed) or "none yet (send /id)")
    while max_loops is None or loops < max_loops:
        loops += 1
        try:
            upd = api.call("getUpdates", {"offset": offset, "timeout": 50})
        except Exception as e:
            print("poll error:", e)
            time.sleep(5)
            continue
        for u in upd.get("result", []):
            offset = u["update_id"] + 1
            post = u.get("channel_post")
            if post and "text" in post and "timi signal" in post["text"].lower():
                # bot is admin of the signals channel: check each signal, send the verdict to the allowed chats
                for target in sorted(allowed):
                    for part in handle(post["text"], target, allowed, run_check):
                        try:
                            api.call("sendMessage", {"chat_id": target, "text": part})
                        except Exception as e:
                            print("send error:", e)
                continue
            msg = u.get("message") or {}
            chat = (msg.get("chat") or {}).get("id")
            if chat is None or "text" not in msg:
                continue
            if "pair:" in msg["text"].lower() and chat in allowed:
                try:
                    api.call("sendMessage", {"chat_id": chat, "text": "Checking, this takes a few seconds."})
                except Exception:
                    pass
            for part in handle(msg["text"], chat, allowed, run_check):
                try:
                    api.call("sendMessage", {"chat_id": chat, "text": part})
                except Exception as e:
                    print("send error:", e)


if __name__ == "__main__":
    tok = os.environ.get("TIMI_BOT_TOKEN", "")
    if not tok:
        sys.exit("Set TIMI_BOT_TOKEN first (see the top of this file).")
    ids = {int(x) for x in os.environ.get("TIMI_ALLOWED_CHAT_IDS", "").replace(" ", "").split(",") if x}
    run(tok, ids)

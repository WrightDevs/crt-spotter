from __future__ import annotations

import json
import os
import urllib.request

from .models import HeadsUp, Setup
from .timeutil import fmt_both


def _fmt(symbol: str, value: float) -> str:
    if symbol == "XAUUSD":
        return f"{value:.2f}"
    if symbol.endswith("JPY") or symbol == "XAGUSD":
        return f"{value:.3f}"
    return f"{value:.5f}"


def format_setup_alert(s: Setup, current_price: float | None = None) -> str:
    price = current_price if current_price is not None else s.c2_close
    side = "above EQ" if price > s.eq else \
        "below EQ" if price < s.eq else "at EQ"
    arrow = "📈" if s.direction == "bullish" else "📉"
    return "\n\n".join([
        f"{arrow} CRT SETUP — {s.symbol} {s.timeframe.capitalize()} {s.direction.upper()}",
        f"C1: CRH {_fmt(s.symbol, s.crh)} | CRL {_fmt(s.symbol, s.crl)} | EQ {_fmt(s.symbol, s.eq)}",
        f"Sweep: {_fmt(s.symbol, s.sweep_extreme)} | C2 close: {_fmt(s.symbol, s.c2_close)}",
        f"C3 now: {_fmt(s.symbol, price)} ({side})",
    ])


def format_heads_up(h: HeadsUp) -> str:
    arrow = "📈" if h.direction == "bullish" else "📉"
    return "\n\n".join([
        f"{arrow} CRT HEADS-UP — {h.symbol} {h.timeframe.capitalize()} "
        f"{h.direction.upper()} (developing)",
        f"C1: CRH {_fmt(h.symbol, h.crh)} | CRL {_fmt(h.symbol, h.crl)} "
        f"| EQ {_fmt(h.symbol, h.eq)}",
        f"Swept: {_fmt(h.symbol, h.sweep_extreme)} — C2 still open",
    ])


class TelegramSender:
    """Sends via Telegram Bot API. Dry-run when token/chat not set.

    The bot token is read from the environment only and never logged.
    """

    def __init__(self, dry_run: bool = False):
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
        self.dry_run = dry_run or not (self.token and self.chat_id)

    def send(self, message: str) -> bool:
        """True if actually sent to Telegram, False if dry-run."""
        if self.dry_run:
            print("[dry-run telegram]\n" + message + "\n")
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = json.dumps({"chat_id": self.chat_id,
                              "text": message}).encode()
        req = urllib.request.Request(
            url, data=payload,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read())
        if not body.get("ok"):
            raise RuntimeError(f"Telegram API error: {body.get('description')}")
        return True


def flush_outbox(db, sender: TelegramSender) -> dict:
    sent = dry = 0
    for row in db.pending_alerts():
        if sender.send(row["message"]):
            db.mark_sent(row["dedup_key"])
            sent += 1
        else:
            db.mark_dry_run(row["dedup_key"])
            dry += 1
    return {"sent": sent, "dry_run": dry}

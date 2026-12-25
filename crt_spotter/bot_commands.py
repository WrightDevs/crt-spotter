"""Telegram bot command handling for multi-user CRT Spotter.

Commands are processed via ``handle_update(update)`` which can be called
from a long-poll loop (current) or a webhook (future). Update offsets are
stored in SQLite so restarts don't reprocess updates.

No new service is needed — the existing worker loop calls
``poll_updates()`` between scans.
"""
from __future__ import annotations

import json
import os
import traceback
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

from .config import Config
from .db import Database
from .users import (
    entitlements_for, effective_pairs_for_user, get_user, grant_plan,
    effective_pairs_for_user, get_user_pairs, list_users, seed_owner, set_user_status,
    toggle_user_pair, upsert_user,
)


class TelegramBot:
    """Thin wrapper over the Telegram Bot API using urllib only."""

    def __init__(self, token: str):
        self.token = token
        self.base = f"https://api.telegram.org/bot{token}"

    def get_updates(self, offset: int | None = None,
                    timeout: int = 5) -> dict:
        """Long-poll getUpdates. Returns the raw JSON response."""
        params: dict[str, str | int] = {"timeout": timeout}
        if offset is not None:
            params["offset"] = offset
        url = self.base + "/getUpdates?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=timeout + 5) as resp:
            return json.loads(resp.read())

    def send_message(self, chat_id: str, text: str,
                     parse_mode: str | None = None) -> bool:
        """Send a text message. Returns True if OK."""
        payload: dict[str, str] = {"chat_id": chat_id, "text": text}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        data = json.dumps(payload).encode()
        req = urllib.request.Request(
            self.base + "/sendMessage",
            data=data,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = json.loads(resp.read())
            return body.get("ok", False)
        except Exception:
            return False

    def answer_callback_query(self, callback_query_id: str) -> None:
        """Ack a callback query (inline keyboard)."""
        try:
            url = (self.base + "/answerCallbackQuery"
                   + "?" + urllib.parse.urlencode(
                       {"callback_query_id": callback_query_id}))
            urllib.request.urlopen(url, timeout=10)
        except Exception:
            pass


def _welcome_text(bot_username: str | None) -> str:
    at = f"@{bot_username}" if bot_username else ""
    return (
        "👋 Welcome to CRT Spotter!\n\n"
        "I spot Candle Range Theory (CRT) setups on Weekly and Daily "
        "candles and send you plain-English Telegram alerts.\n\n"
        "How it works:\n"
        "• C1 = a closed weekly/daily candle defining CRH (top), EQ "
        "(midpoint), CRL (bottom)\n"
        "• C2 = a later candle that sweeps one side of C1 by at least "
        "max(2 ticks, spread), leaves the other side untouched, and "
        "closes back inside → SETUP alert\n"
        "• C3 = the candle after C2 — watch it for your own analysis\n"
        "• Chained CRTs: C2 becomes the next C1, so C3 can start a new "
        "setup immediately\n\n"
        "Spotter only — no entry signals, no stop/target advice, no "
        "order execution. You do all analysis and entries yourself.\n\n"
        "Commands:\n"
        "/start — register & show settings\n"
        "/stop — pause alerts\n"
        "/help — this message\n"
        "/pairs — choose which instruments you monitor\n"
        "/status — show your plan and pairs\n"
    )


def _help_text() -> str:
    return (
        "📘 CRT Spotter — how it works\n\n"
        "Candle Range Theory (CRT) setups:\n"
        "1. C1 = closed candle: CRH = high, CRL = low, EQ = midpoint\n"
        "2. C2 = sweeps one side of C1 (by at least max(2 ticks, "
        "spread)), other side untouched, closes back inside\n"
        "   → Bullish if CRL swept, bearish if CRH swept\n"
        "3. C3 = the candle after C2 — this is where you do your own "
        "analysis\n\n"
        "Spotter only: no entry signals, no stop/target advice, no "
        "order execution, never requests trading credentials.\n\n"
        "Commands:\n"
        "/start — register & show settings\n"
        "/stop — pause alerts\n"
        "/start — reactivate\n"
        "/help — this message\n"
        "/pairs — toggle instruments\n"
        "/status — your plan & pairs\n"
    )


def handle_update(update: dict, db: Database, cfg: Config,
                  bot: TelegramBot) -> None:
    """Process a single Telegram update. Never raises on malformed input.

    Safe to call from a webhook or a long-poll loop.
    """
    try:
        _handle_update_impl(update, db, cfg, bot)
    except Exception:  # noqa: BLE001 — never crash the loop on bad input
        pass


def _handle_update_impl(update: dict, db: Database, cfg: Config,
                        bot: TelegramBot) -> None:
    message = update.get("message") or update.get("edited_message")
    if not message:
        return

    chat = message.get("chat") or {}
    chat_id = str(chat.get("id"))
    if not chat_id:
        return

    text = (message.get("text") or "").strip()
    if not text:
        return

    username = chat.get("username")
    first_name = chat.get("first_name")
    parts = text.split()
    command = parts[0].lower()
    # Strip bot username suffix if present: /start@botname
    if "@" in command:
        command = command.split("@")[0]

    # --- /start ---------------------------------------------------------
    if command == "/start":
        existing = get_user(db, chat_id)
        user = upsert_user(db, chat_id, username=username,
                           first_name=first_name)
        # Reactivate if previously stopped
        if existing and existing.status == "stopped":
            set_user_status(db, chat_id, "active")
            user = get_user(db, chat_id)
        text_out = _welcome_text(cfg.bot_username)
        if existing and existing.status == "stopped":
            text_out += "\n\nYou were previously stopped. You're back " \
                "active — alerts will resume."
        bot.send_message(chat_id, text_out)
        return

    # --- /stop ----------------------------------------------------------
    if command == "/stop":
        user = set_user_status(db, chat_id, "stopped")
        if user:
            bot.send_message(chat_id,
                "⏸️ Alerts paused. Send /start anytime to reactivate.")
        return

    # --- /help ----------------------------------------------------------
    if command == "/help":
        bot.send_message(chat_id, _help_text())
        return

    # --- /status --------------------------------------------------------
    if command == "/status":
        user = get_user(db, chat_id)
        if not user:
            bot.send_message(chat_id,
                "You're not registered. Send /start first.")
            return
        ent = entitlements_for(user, cfg)
        pairs = effective_pairs_for_user(db, user, cfg)
        pairs_str = ", ".join(pairs) if pairs else "(none)"
        heads_up = "on" if ent["heads_up"] else "off"
        chart = "on" if ent["chart"] else "off"
        since = user.created_at[:10] if user.created_at else "?"
        text_out = (
            f"📊 Your status\n"
            f"Plan: {user.plan}\n"
            f"Status: {user.status}\n"
            f"Pairs: {pairs_str}\n"
            f"Heads-up: {heads_up}\n"
            f"Charts: {chart}\n"
            f"Member since: {since}"
        )
        bot.send_message(chat_id, text_out)
        return

    # --- /pairs ---------------------------------------------------------
    if command == "/pairs":
        user = get_user(db, chat_id)
        if not user:
            bot.send_message(chat_id,
                "You're not registered. Send /start first.")
            return
        ent = entitlements_for(user, cfg)
        entitled = set(ent["pairs"])
        current = set(effective_pairs_for_user(db, user, cfg))
        # Build inline keyboard as text lines since inline_keyboard
        # markup via urllib is more complex; use simple text list.
        lines = ["Choose pairs to monitor (reply with pair symbol to toggle):\n"]
        for p in sorted(entitled):
            mark = "✅" if p in current else "⭕"
            lines.append(f"{mark} {p}")
        lines.append(
            "\nReply with a pair symbol (e.g. EURUSD) to toggle it on/off."
        )
        # Store that we're awaiting a pair toggle — we handle any text
        # that looks like a pair symbol below.
        bot.send_message(chat_id, "\n".join(lines))
        return

    # --- Pair toggle (plain symbol text) --------------------------------
    user = get_user(db, chat_id)
    if user and text.upper() in cfg.pairs:
        pair = text.upper()
        ent = entitlements_for(user, cfg)
        if pair not in ent["pairs"]:
            bot.send_message(chat_id,
                f"{pair} is not in your plan ({user.plan}).")
            return
        current = set(effective_pairs_for_user(db, user, cfg))
        enable = pair not in current
        toggle_user_pair(db, chat_id, pair, enable)
        action = "added" if enable else "removed"
        bot.send_message(chat_id,
            f"{pair} {action} from your monitored pairs.")
        return

    # --- /users (owner only) -------------------------------------------
    if command == "/users":
        if cfg.owner_chat_id and chat_id == cfg.owner_chat_id:
            summary = db.count_users_by_plan_status()
            lines = ["👥 User counts by plan / status:\n"]
            for plan, statuses in sorted(summary.items()):
                status_str = "; ".join(
                    f"{s}: {c}" for s, c in sorted(statuses.items()))
                lines.append(f"{plan}: {status_str}")
            bot.send_message(chat_id, "\n".join(lines))
        else:
            bot.send_message(chat_id, "Owner-only command.")
        return

    # --- /grant <chat_id> <plan> (owner only) -------------------------
    if command == "/grant":
        if not (cfg.owner_chat_id and chat_id == cfg.owner_chat_id):
            bot.send_message(chat_id, "Owner-only command.")
            return
        if len(parts) < 3:
            bot.send_message(chat_id,
                "Usage: /grant <chat_id> <plan>")
            return
        target_chat_id = parts[1]
        plan = parts[2].lower()
        user = grant_plan(db, target_chat_id, plan)
        if user:
            bot.send_message(chat_id,
                f"Granted {plan} to {target_chat_id}.")
        else:
            bot.send_message(chat_id, "Failed to grant plan.")
        return

    # --- Unknown command ------------------------------------------------
    bot.send_message(chat_id,
        "Unknown command. Send /help for available commands.")


def get_update_offset(db: Database) -> int:
    """Return the last processed update offset, or 0."""
    val = db.get_state("tg_update_offset")
    return int(val) if val else 0


def save_update_offset(db: Database, offset: int) -> None:
    """Persist the last processed update offset."""
    db.set_state("tg_update_offset", str(offset))


def poll_loop(db_path, cfg: Config, stop_event=None) -> None:
    """Long-poll Telegram commands continuously in its own thread.

    Uses its own Database connection so command replies are never
    blocked by the scan loop or its sleep interval.
    """
    import time as _time
    db = Database(db_path)
    try:
        while stop_event is None or not stop_event.is_set():
            try:
                token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
                if not token:
                    _time.sleep(30)
                    continue
                bot = TelegramBot(token)
                offset = get_update_offset(db)
                resp = bot.get_updates(offset=offset, timeout=25)
                for upd in resp.get("result", []):
                    try:
                        handle_update(upd, db, cfg, bot)
                    except Exception:
                        traceback.print_exc()
                        continue
                    save_update_offset(db, upd.get("update_id", 0) + 1)
            except Exception:
                traceback.print_exc()
                _time.sleep(5)
    finally:
        db.close()


def poll_updates(db: Database, cfg: Config,
                 bot: TelegramBot | None = None) -> None:
    """Poll Telegram getUpdates once and handle any updates.

    Call this from the worker loop between scans. Uses a short timeout
    so it doesn't block scanning for long.
    """
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        # No bot token configured — skip polling.
        return
    if bot is None:
        bot = TelegramBot(token)
    offset = get_update_offset(db)
    try:
        resp = bot.get_updates(offset=offset, timeout=2)
    except Exception:
        return
    updates = resp.get("result", [])
    for upd in updates:
        try:
            handle_update(upd, db, cfg, bot)
        except Exception:
            traceback.print_exc()
            continue  # offset not advanced: update will be retried
        uid = upd.get("update_id", 0)
        save_update_offset(db, uid + 1)
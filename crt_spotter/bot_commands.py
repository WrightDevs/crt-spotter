"""Telegram bot commands for multi-user CRT Spotter.

Short, professional messages. Inline buttons for pairs/menu.
Command menu is registered via setMyCommands on startup (no BotFather
setup needed). handle_update() is shared by the long-poll thread now
and a webhook later.
"""
from __future__ import annotations

import json
import os
import traceback
import urllib.parse
import urllib.request

from .config import Config
from .db import Database
from .users import (
    count_users_by_plan_status, effective_pairs_for_user,
    entitlements_for, get_user, grant_plan,
    set_user_status, toggle_user_pair, upsert_user,
)

COMMANDS = [
    {"command": "start", "description": "Start alerts"},
    {"command": "recent", "description": "Live CRTs yet to play out"},
    {"command": "pairs", "description": "Choose instruments"},
    {"command": "status", "description": "Your plan and settings"},
    {"command": "help", "description": "How CRT Spotter works"},
    {"command": "stop", "description": "Pause alerts"},
]

WELCOME = (
    "<b>CRT Spotter</b>\n"
    "Weekly &amp; Daily Candle Range Theory alerts, in plain English.\n\n"
    "You're in. All 13 instruments are on.\n"
    "<i>Spotter only — your analysis, your entry.</i>"
)
WELCOME_BACK = "<b>CRT Spotter</b>\nAlerts resumed. You're all set."
HELP = (
    "<b>How it works</b>\n"
    "<b>C1</b> — closed candle. Its high/low are the range (CRH/CRL), "
    "midpoint is EQ.\n"
    "<b>C2</b> — sweeps one side, closes back inside. That's the setup.\n"
    "<b>C3</b> — next candle. Your analysis, your entry.\n\n"
    "▲ Bullish (low swept) · ▼ Bearish (high swept)\n"
    "Forming — C2 still open, not confirmed\n"
    "Invalidated — C3 re-swept the level, setup dead\n\n"
    "<i>No signals, stops or targets. Spotter only.</i>"
)
NOT_REGISTERED = "Send /start first."
UNKNOWN = "Didn't catch that. Use the menu below."


def _menu_keyboard() -> dict:
    return {"inline_keyboard": [
        [{"text": "Recent CRTs", "callback_data": "menu:recent"},
         {"text": "Instruments", "callback_data": "menu:pairs"}],
        [{"text": "Status", "callback_data": "menu:status"},
         {"text": "How it works", "callback_data": "menu:help"}],
        [{"text": "Pause alerts", "callback_data": "menu:stop"}],
    ]}


def _pairs_keyboard(db, user, cfg) -> dict:
    ent = entitlements_for(user, cfg)
    current = set(effective_pairs_for_user(db, user, cfg))
    rows, row = [], []
    for p in sorted(ent["pairs"]):
        mark = "✓" if p in current else "—"
        row.append({"text": f"{mark} {p}", "callback_data": f"pair:{p}"})
        if len(row) == 3:
            rows.append(row); row = []
    if row:
        rows.append(row)
    rows.append([{"text": "All on", "callback_data": "pair:ALL_ON"},
                 {"text": "All off", "callback_data": "pair:ALL_OFF"},
                 {"text": "Done", "callback_data": "menu:status"}])
    return {"inline_keyboard": rows}


class TelegramBot:
    """Thin Telegram Bot API wrapper (urllib only)."""

    def __init__(self, token: str):
        self.token = token
        self.base = f"https://api.telegram.org/bot{token}"

    def _call(self, method: str, payload: dict | None = None,
              timeout: int = 30) -> dict:
        data = json.dumps(payload or {}).encode()
        req = urllib.request.Request(
            f"{self.base}/{method}", data=data,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())

    def get_updates(self, offset: int | None = None, timeout: int = 5) -> dict:
        params: dict = {"timeout": timeout,
                        "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            params["offset"] = offset
        return self._call("getUpdates", params, timeout=timeout + 5)

    def send_message(self, chat_id: str, text: str,
                     reply_markup: dict | None = None) -> bool:
        payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                   "disable_web_page_preview": True}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            return bool(self._call("sendMessage", payload).get("ok"))
        except Exception:
            return False

    def edit_message(self, chat_id: str, message_id: int, text: str,
                     reply_markup: dict | None = None) -> bool:
        payload = {"chat_id": chat_id, "message_id": message_id,
                   "text": text, "parse_mode": "HTML"}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            return bool(self._call("editMessageText", payload).get("ok"))
        except Exception:
            return False

    def answer_callback_query(self, callback_query_id: str,
                              text: str | None = None) -> None:
        try:
            payload = {"callback_query_id": callback_query_id}
            if text:
                payload["text"] = text
            self._call("answerCallbackQuery", payload, timeout=10)
        except Exception:
            pass

    def send_photo(self, chat_id: str, photo_bytes: bytes,
                   caption: str) -> bool:
        from .alerts import _multipart_form_data
        body, ctype = _multipart_form_data(
            {"chat_id": chat_id, "caption": caption},
            {"photo": ("chart.png", photo_bytes, "image/png")})
        req = urllib.request.Request(
            f"{self.base}/sendPhoto", data=body,
            headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return bool(json.loads(resp.read()).get("ok"))
        except Exception:
            return False

    def setup_profile(self) -> None:
        """Register the / command menu + descriptions. Idempotent;
        replaces manual BotFather setup."""
        try:
            self._call("setMyCommands", {"commands": COMMANDS})
            self._call("setMyShortDescription", {
                "short_description":
                "Weekly & Daily CRT alerts on Telegram. Spotter only."})
            self._call("setMyDescription", {
                "description":
                "CRT Spotter watches 13 instruments for Weekly and Daily "
                "Candle Range Theory setups and alerts you in plain "
                "English when C2 sweeps the range and closes back "
                "inside.\n\nSpotter only — your analysis, your entry."})
        except Exception:
            traceback.print_exc()


def _status_text(db, user, cfg) -> str:
    ent = entitlements_for(user, cfg)
    pairs = effective_pairs_for_user(db, user, cfg)
    return (
        "<b>Your status</b>\n"
        f"Plan: <b>{user.plan}</b> · Alerts: <b>{user.status}</b>\n"
        f"Instruments: <b>{len(pairs)}/{len(ent['pairs'])}</b> on\n"
        f"Heads-up alerts: <b>{'on' if ent['heads_up'] else 'off'}</b> · "
        f"Charts: <b>{'on' if ent['chart'] else 'off'}</b>"
    )


def _pairs_text(db, user, cfg) -> str:
    pairs = effective_pairs_for_user(db, user, cfg)
    return f"<b>Instruments</b> — {len(pairs)} on\nTap to toggle."


def _live_setups(db, user, cfg):
    """Setups still to play out: status live, C3 not yet closed,
    filtered to the user's instruments."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    pairs = set(effective_pairs_for_user(db, user, cfg))
    rows = db.conn.execute(
        "SELECT rowid, * FROM setups WHERE status='live' "
        "AND (c3_close_time IS NULL OR c3_close_time > ?) "
        "ORDER BY c2_close_time DESC LIMIT 20", (now,)).fetchall()
    seen, out = set(), []
    for r in rows:
        if r["symbol"] not in pairs:
            continue
        key = (r["symbol"], r["timeframe"], r["direction"],
               round(r["crh"], 5), round(r["crl"], 5))
        if key in seen:  # duplicate live rows from replays
            continue
        seen.add(key)
        out.append(r)
    return out


def _send_recent(db, cfg, bot, chat_id, user) -> None:
    rows = _live_setups(db, user, cfg)
    if not rows:
        bot.send_message(chat_id,
            "<b>Recent CRTs</b>\nNone live right now. "
            "New setups land here as C2 closes.", _menu_keyboard())
        return
    lines = [f"<b>Recent CRTs</b> — {len(rows)} live, yet to play out"]
    buttons = []
    for r in rows:
        arrow = "▲" if r["direction"] == "bullish" else "▼"
        from .alerts import _fmt
        lines.append(
            f"{arrow} <b>{r['symbol']}</b> {r['timeframe'].capitalize()} "
            f"{r['direction']} · CRH {_fmt(r['symbol'], r['crh'])} · "
            f"CRL {_fmt(r['symbol'], r['crl'])}")
        buttons.append([{"text": f"Resend {r['symbol']} "
                         f"{r['timeframe'].capitalize()}",
                         "callback_data": f"resend:{r['rowid']}"}])
    buttons.append([{"text": "Resend all", "callback_data": "resend:all"}])
    bot.send_message(chat_id, "\n".join(lines),
                     {"inline_keyboard": buttons})


def _resend_setup(db, cfg, bot, chat_id, row) -> None:
    from .alerts import _fmt
    """Resend one setup with its chart image, as originally sent."""
    out = db.conn.execute(
        "SELECT message, chart_blob FROM alerts_outbox "
        "WHERE dedup_key LIKE ? AND kind='setup' "
        "ORDER BY chart_blob IS NULL, rowid DESC LIMIT 1",
        (f"%setup:{row['setup_key']}",)).fetchone()
    if out is not None:
        if out["chart_blob"]:
            import re
            caption = re.sub(r"</?b>", "",
                             "\n".join(out["message"].split("\n")[:2]))
            bot.send_photo(chat_id, out["chart_blob"], caption)
        bot.send_message(chat_id, out["message"])
        return
    arrow = "▲" if row["direction"] == "bullish" else "▼"
    bot.send_message(chat_id, "\n".join([
        f"{arrow} <b>{row['symbol']} · {row['timeframe'].capitalize()} · "
        f"{row['direction'].capitalize()} CRT</b>",
        f"CRH <b>{_fmt(row['symbol'], row['crh'])}</b> · "
        f"EQ <b>{_fmt(row['symbol'], row['eq'])}</b> · "
        f"CRL <b>{_fmt(row['symbol'], row['crl'])}</b>",
        f"Sweep {_fmt(row['symbol'], row['sweep_extreme'])} "
        f"({row['sweep_depth_pct']:.1f}% of range) → "
        f"C2 closed {_fmt(row['symbol'], row['c2_close'])}",
        "<i>Spotter only — your analysis, your entry.</i>",
    ]))


def handle_update(update: dict, db: Database, cfg: Config,
                  bot: TelegramBot) -> None:
    """Process one update. Never raises on malformed input."""
    try:
        if update.get("callback_query"):
            _handle_callback(update["callback_query"], db, cfg, bot)
        else:
            _handle_message(update, db, cfg, bot)
    except Exception:
        traceback.print_exc()


def _handle_callback(cb: dict, db, cfg, bot) -> None:
    chat_id = str((cb.get("message") or {}).get("chat", {}).get("id") or "")
    message_id = (cb.get("message") or {}).get("message_id")
    data = cb.get("data") or ""
    user = get_user(db, chat_id) if chat_id else None
    if not user:
        bot.answer_callback_query(cb["id"], "Send /start first.")
        return
    if data.startswith("pair:"):
        ent = entitlements_for(user, cfg)
        current = set(effective_pairs_for_user(db, user, cfg))
        target = data[5:]
        if target == "ALL_ON":
            for p in ent["pairs"]:
                toggle_user_pair(db, chat_id, p, True)
            note = "All instruments on."
        elif target == "ALL_OFF":
            for p in ent["pairs"]:
                toggle_user_pair(db, chat_id, p, False)
            note = "All instruments off."
        elif target in ent["pairs"]:
            enable = target not in current
            toggle_user_pair(db, chat_id, target, enable)
            note = f"{target} {'on' if enable else 'off'}."
        else:
            note = "Not in your plan."
        bot.answer_callback_query(cb["id"], note)
        if message_id:
            bot.edit_message(chat_id, message_id, _pairs_text(db, user, cfg),
                             _pairs_keyboard(db, user, cfg))
        return
    bot.answer_callback_query(cb["id"])
    if data == "menu:recent":
        _send_recent(db, cfg, bot, chat_id, user)
    elif data.startswith("resend:"):
        target = data[7:]
        rows = _live_setups(db, user, cfg)
        if target == "all":
            for r in rows:
                _resend_setup(db, cfg, bot, chat_id, r)
        else:
            match = [r for r in rows if str(r["rowid"]) == target]
            if match:
                _resend_setup(db, cfg, bot, chat_id, match[0])
            else:
                bot.send_message(chat_id,
                    "That setup is no longer live.", _menu_keyboard())
    elif data == "menu:pairs":
        bot.send_message(chat_id, _pairs_text(db, user, cfg),
                         _pairs_keyboard(db, user, cfg))
    elif data == "menu:status":
        bot.send_message(chat_id, _status_text(db, user, cfg),
                         _menu_keyboard())
    elif data == "menu:help":
        bot.send_message(chat_id, HELP, _menu_keyboard())
    elif data == "menu:stop":
        set_user_status(db, chat_id, "stopped")
        bot.send_message(chat_id,
                         "Alerts paused. Send /start to resume.")


def _handle_message(update: dict, db, cfg, bot) -> None:
    message = update.get("message") or update.get("edited_message")
    if not message:
        return
    chat = message.get("chat") or {}
    if chat.get("type") not in (None, "private"):
        return  # private chats only; ignore groups/channels
    chat_id = str(chat.get("id") or "")
    text = (message.get("text") or "").strip()
    if not chat_id or not text:
        return
    parts = text.split()
    command = parts[0].lower().split("@")[0]
    _u = get_user(db, chat_id)
    is_owner = (bool(cfg.owner_chat_id) and chat_id == cfg.owner_chat_id) \
        or (_u is not None and _u.plan == "owner")

    if command == "/start":
        existing = get_user(db, chat_id)
        upsert_user(db, chat_id, username=chat.get("username"),
                    first_name=chat.get("first_name"))
        if existing and existing.status == "stopped":
            set_user_status(db, chat_id, "active")
            bot.send_message(chat_id, WELCOME_BACK, _menu_keyboard())
        elif existing:
            user = get_user(db, chat_id)
            bot.send_message(chat_id, _status_text(db, user, cfg),
                             _menu_keyboard())
        else:
            bot.send_message(chat_id, WELCOME, _menu_keyboard())
        return

    if command == "/stop":
        if set_user_status(db, chat_id, "stopped"):
            bot.send_message(chat_id,
                             "Alerts paused. Send /start to resume.")
        else:
            bot.send_message(chat_id, NOT_REGISTERED)
        return

    if command == "/help":
        bot.send_message(chat_id, HELP, _menu_keyboard())
        return

    if command == "/recent":
        user = get_user(db, chat_id)
        if not user:
            bot.send_message(chat_id, NOT_REGISTERED)
        else:
            _send_recent(db, cfg, bot, chat_id, user)
        return

    if command in ("/status", "/pairs"):
        user = get_user(db, chat_id)
        if not user:
            bot.send_message(chat_id, NOT_REGISTERED)
        elif command == "/status":
            bot.send_message(chat_id, _status_text(db, user, cfg),
                             _menu_keyboard())
        else:
            bot.send_message(chat_id, _pairs_text(db, user, cfg),
                             _pairs_keyboard(db, user, cfg))
        return

    if command == "/test" and is_owner:
        _send_test_alert(db, cfg, bot, chat_id)
        return

    if command == "/users" and is_owner:
        summary = count_users_by_plan_status(db)
        lines = ["<b>Users</b>"]
        for plan, statuses in sorted(summary.items()):
            lines.append(f"{plan}: " + ", ".join(
                f"{s} {c}" for s, c in sorted(statuses.items())))
        bot.send_message(chat_id, "\n".join(lines))
        return

    if command == "/stats" and is_owner:
        from .dashboard import collect_metrics
        m = collect_metrics(cfg.db_path)
        u, st, a, pl = m["users"], m["setups"], m["alerts"], m["platform"]
        plans = " · ".join(f"{k} {v}" for k, v in sorted(u["by_plan"].items()))
        top = ", ".join(f"{k} {v}" for k, v in
                        list(st["by_symbol"].items())[:5])
        bot.send_message(chat_id, "\n".join([
            "<b>CRT Spotter stats</b>",
            f"Users: <b>{u['total']}</b> ({u['active']} active, "
            f"{u['stopped']} stopped, {u['blocked']} blocked)",
            f"Plans: {plans}",
            f"New: {u['new_24h']} today · {u['new_7d']} this week · "
            f"{u['new_30d']} this month",
            f"Live CRTs: <b>{st['live']}</b> · spotted all-time {st['total']} "
            f"({st['last_7d']} this week, {st['invalidated']} invalidated)",
            f"Top instruments: {top}",
            f"Alerts sent: {a['sent']} ({a['sent_24h']} in 24h)",
            f"API credits today: {pl['api_credits_today']}",
        ]))
        return

    if command == "/announce" and is_owner:
        msg = text[len(parts[0]):].strip()
        if not msg:
            bot.send_message(chat_id, "Usage: /announce <message>")
            return
        rows = db.conn.execute(
            "SELECT telegram_chat_id FROM users WHERE status='active'"
        ).fetchall()
        sent = sum(1 for r in rows
                   if bot.send_message(r[0], msg))
        bot.send_message(chat_id, f"Announced to {sent}/{len(rows)} users.")
        return

    if command == "/grant" and is_owner:
        if len(parts) < 3:
            bot.send_message(chat_id, "Usage: /grant &lt;chat_id&gt; &lt;plan&gt;")
        elif grant_plan(db, parts[1], parts[2].lower()):
            bot.send_message(chat_id,
                             f"{parts[1]} → {parts[2].lower()}")
        else:
            bot.send_message(chat_id, "Couldn't grant that plan.")
        return

    if command.startswith("/"):
        bot.send_message(chat_id, UNKNOWN, _menu_keyboard())
        return

    # Plain text: pair symbol toggles, anything else gets the menu.
    user = get_user(db, chat_id)
    if user and text.upper() in cfg.pairs:
        pair = text.upper()
        ent = entitlements_for(user, cfg)
        if pair not in ent["pairs"]:
            bot.send_message(chat_id, f"{pair} isn't in your plan.")
            return
        enable = pair not in set(effective_pairs_for_user(db, user, cfg))
        toggle_user_pair(db, chat_id, pair, enable)
        bot.send_message(chat_id, f"{pair} "
                                  f"{'on' if enable else 'off'}.",
                         _pairs_keyboard(db, user, cfg))
        return
    bot.send_message(chat_id, UNKNOWN if user else NOT_REGISTERED,
                     _menu_keyboard() if user else None)


def _send_test_alert(db, cfg, bot, chat_id: str) -> None:
    """Owner-only /test: resend the most recent alert (chart image +
    text) exactly as users received it, labelled TEST."""
    row = db.conn.execute(
        "SELECT message, chart_blob FROM alerts_outbox "
        "WHERE chart_blob IS NOT NULL ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    if row is None:
        row = db.conn.execute(
            "SELECT message, chart_blob FROM alerts_outbox "
            "ORDER BY rowid DESC LIMIT 1").fetchone()
    if row is None:
        bot.send_message(chat_id, "No alerts stored yet to test with.")
        return
    message = "<b>TEST</b>\n" + row["message"]
    if row["chart_blob"]:
        caption = "\n".join(
            l for l in row["message"].split("\n")[:2])
        import re
        caption = re.sub(r"</?b>", "", caption)
        bot.send_photo(chat_id, row["chart_blob"], "TEST\n" + caption)
    bot.send_message(chat_id, message)


def get_update_offset(db: Database) -> int:
    val = db.get_state("tg_update_offset")
    return int(val) if val else 0


def save_update_offset(db: Database, offset: int) -> None:
    db.set_state("tg_update_offset", str(offset))


def poll_loop(db_path, cfg: Config, stop_event=None) -> None:
    """Long-poll commands continuously in its own thread."""
    import time as _time
    db = Database(db_path)
    profile_done = False
    try:
        while stop_event is None or not stop_event.is_set():
            try:
                token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
                if not token:
                    _time.sleep(30)
                    continue
                bot = TelegramBot(token)
                if not profile_done:
                    bot.setup_profile()
                    profile_done = True
                resp = bot.get_updates(offset=get_update_offset(db),
                                       timeout=25)
                for upd in resp.get("result", []):
                    handle_update(upd, db, cfg, bot)
                    save_update_offset(db, upd.get("update_id", 0) + 1)
            except Exception:
                traceback.print_exc()
                _time.sleep(5)
    finally:
        db.close()


def poll_updates(db: Database, cfg: Config,
                 bot: TelegramBot | None = None) -> None:
    """One-shot poll (kept for scan-once/manual use)."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        return
    bot = bot or TelegramBot(token)
    try:
        resp = bot.get_updates(offset=get_update_offset(db), timeout=2)
    except Exception:
        return
    for upd in resp.get("result", []):
        handle_update(upd, db, cfg, bot)
        save_update_offset(db, upd.get("update_id", 0) + 1)

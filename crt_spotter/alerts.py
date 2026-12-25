from __future__ import annotations

import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from .models import HeadsUp, Setup
from .timeutil import fmt_both


def _fmt(symbol: str, value: float) -> str:
    if symbol == "XAUUSD":
        return f"{value:.2f}"
    if symbol.endswith("JPY") or symbol == "XAGUSD":
        return f"{value:.3f}"
    return f"{value:.5f}"


def _dir(s) -> str:
    return "🟢" if s.direction == "bullish" else "🔴"


def format_setup_alert(s: Setup, current_price: float | None = None,
                       is_fallback: bool = False) -> str:
    """Short, scannable setup alert. HTML parse mode."""
    price = current_price if current_price is not None else s.c2_close
    side = "above EQ" if price > s.eq else "below EQ" if price < s.eq else "at EQ"
    lines = [
        f"{_dir(s)} <b>{s.symbol} · {s.timeframe.capitalize()} · "
        f"{s.direction.capitalize()} CRT</b>",
        f"CRH <b>{_fmt(s.symbol, s.crh)}</b> · EQ <b>{_fmt(s.symbol, s.eq)}</b> · "
        f"CRL <b>{_fmt(s.symbol, s.crl)}</b>",
        f"Sweep {_fmt(s.symbol, s.sweep_extreme)} "
        f"({s.sweep_depth_pct:.1f}% of range) → C2 closed "
        f"{_fmt(s.symbol, s.c2_close)}",
        f"Now {_fmt(s.symbol, price)} — {side}",
    ]
    lines += _alert_tail(s, is_fallback=is_fallback)
    return "\n".join(lines)


def format_invalidation(s: Setup, re_sweep_price: float) -> str:
    level = s.crh if s.direction == "bearish" else s.crl
    name = "CRH" if s.direction == "bearish" else "CRL"
    return "\n".join([
        f"⚪ <b>{s.symbol} · {s.timeframe.capitalize()} · "
        f"{s.direction.capitalize()} CRT invalidated</b>",
        f"C3 re-swept {name} {_fmt(s.symbol, level)} "
        f"(traded {_fmt(s.symbol, re_sweep_price)}). Setup dead.",
    ])


def format_heads_up(h: HeadsUp) -> str:
    lines = [
        f"🟡 <b>{h.symbol} · {h.timeframe.capitalize()} · "
        f"{h.direction.capitalize()} CRT forming</b>",
        f"CRH <b>{_fmt(h.symbol, h.crh)}</b> · EQ <b>{_fmt(h.symbol, h.eq)}</b> · "
        f"CRL <b>{_fmt(h.symbol, h.crl)}</b>",
        f"Swept {_fmt(h.symbol, h.sweep_extreme)} — C2 still open. "
        f"Confirms only if C2 closes back inside.",
    ]
    if getattr(h, "c2_close_time", None):
        lines.append(f"C2 closes {fmt_both(h.c2_close_time)}")
    return "\n".join(lines)


def caption_setup(s: Setup, current_price: float | None = None) -> str:
    price = current_price if current_price is not None else s.c2_close
    side = "above EQ" if price > s.eq else "below EQ" if price < s.eq else "at EQ"
    return (
        f"{_dir(s)} {s.symbol} · {s.timeframe.capitalize()} · {s.direction}\n"
        f"CRH {_fmt(s.symbol, s.crh)} · EQ {_fmt(s.symbol, s.eq)} · "
        f"CRL {_fmt(s.symbol, s.crl)}\n"
        f"Sweep {_fmt(s.symbol, s.sweep_extreme)} "
        f"({s.sweep_depth_pct:.1f}%) → C2 {_fmt(s.symbol, s.c2_close)}\n"
        f"Now {_fmt(s.symbol, price)} — {side}"
    )


def caption_heads_up(h: HeadsUp) -> str:
    return (
        f"🟡 {h.symbol} · {h.timeframe.capitalize()} · {h.direction} forming\n"
        f"CRH {_fmt(h.symbol, h.crh)} · EQ {_fmt(h.symbol, h.eq)} · "
        f"CRL {_fmt(h.symbol, h.crl)}\n"
        f"Swept {_fmt(h.symbol, h.sweep_extreme)} — C2 still open"
    )


def _alert_tail(s: Setup, is_fallback: bool = False) -> list[str]:
    lines = []
    if s.c3_close_time:
        lines.append(f"C3 closes {fmt_both(s.c3_close_time)}")
    if s.tags:
        t = s.tags
        bits = []
        if t.get("prior_level") not in (None, "?", "no"):
            bits.append(f"prior level {t['prior_level']}")
        if t.get("htf_fvg") not in (None, "?", "no"):
            bits.append(f"HTF FVG {t['htf_fvg']}")
        if t.get("weekly_agreement") not in (None, "?"):
            bits.append(str(t["weekly_agreement"]))
        if t.get("sweep_session") not in (None, "?"):
            bits.append(f"{t['sweep_session']} sweep")
        if bits:
            lines.append(" · ".join(bits))
    if is_fallback or s.data_status != "live":
        src = s.source + (f", {s.source_symbol}" if s.source_symbol
                          and s.source_symbol != s.symbol else "")
        lines.append(f"⚠️ Data {s.data_status} ({src}"
                     + (" — fallback" if is_fallback else "") + ")")
    lines.append("<i>Spotter only — your analysis, your entry.</i>")
    return lines


def _multipart_form_data(fields: dict, files: dict) -> tuple[bytes, str]:
    """Build multipart/form-data body for urllib.

    fields: dict of name -> str
    files: dict of name -> (filename, bytes, content_type)
    Returns (body_bytes, content_type_header).
    """
    boundary = "----CRTSpotterBoundary" + os.urandom(8).hex()
    parts = []

    for name, value in fields.items():
        parts.append(f"--{boundary}".encode())
        parts.append(f'Content-Disposition: form-data; name="{name}"'.encode())
        parts.append(b"Content-Type: text/plain; charset=utf-8")
        parts.append(b"")
        parts.append(str(value).encode("utf-8"))

    for name, (filename, data, ctype) in files.items():
        parts.append(f"--{boundary}".encode())
        parts.append(
            f'Content-Disposition: form-data; name="{name}"; '
            f'filename="{filename}"'.encode())
        parts.append(f"Content-Type: {ctype}".encode())
        parts.append(b"")
        parts.append(data)

    parts.append(f"--{boundary}--".encode())
    parts.append(b"")
    body = b"\r\n".join(parts)
    content_type = f"multipart/form-data; boundary={boundary}"
    return body, content_type


class TelegramSender:
    """Sends via Telegram Bot API. Dry-run when token/chat not set.

    The bot token is read from the environment only and never logged.
    Each send targets a specific chat_id (multi-user support).
    """

    def __init__(self, dry_run: bool = False):
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        self._legacy_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
        self.dry_run = dry_run or not bool(self.token)
        # Per-chat retry-after timestamps for 429 handling.
        self._retry_after: dict[str, float] = {}

    # -- text -----------------------------------------------------------
    def send(self, chat_id: str, message: str) -> bool:
        """Send a text message to chat_id. True if sent, False if
        dry-run or blocked/unreachable."""
        if self.dry_run:
            print(f"[dry-run telegram -> {chat_id}]\n{message}\n")
            return False
        now = time.time()
        retry = self._retry_after.get(chat_id, 0)
        if now < retry:
            return False  # rate-limited for this chat
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = json.dumps({"chat_id": chat_id, "text": message, "parse_mode": "HTML", "disable_web_page_preview": True}).encode()
        req = urllib.request.Request(
            url, data=payload,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = json.loads(resp.read())
            if not body.get("ok"):
                desc = body.get("description", "")
                if "429" in str(desc) or "Too Many Requests" in desc:
                    # Parse retry_after if present
                    self._retry_after[chat_id] = now + 30
                    return False
                if "403" in str(desc) or "blocked" in desc.lower():
                    return "blocked"  # type: ignore[return-value]
                return False
            return True
        except urllib.error.HTTPError as e:
            if e.code == 429:
                self._retry_after[chat_id] = now + 30
                return False
            if e.code == 403:
                return "blocked"
            return False
        except Exception:
            return False

    # -- photo ----------------------------------------------------------
    def send_photo(self, chat_id: str, photo_bytes: bytes,
                   caption: str) -> bool:
        """Send a photo via sendPhoto (multipart/form-data, urllib only).

        True if sent, False if dry-run or blocked/unreachable,
        "blocked" if the bot was blocked by the user.
        """
        if self.dry_run:
            print(f"[dry-run telegram photo -> {chat_id}] "
                  f"{len(photo_bytes)} bytes, caption: {caption[:60]}...")
            return False
        now = time.time()
        retry = self._retry_after.get(chat_id, 0)
        if now < retry:
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendPhoto"
        body, content_type = _multipart_form_data(
            {"chat_id": chat_id, "caption": caption},
            {"photo": ("chart.png", photo_bytes, "image/png")},
        )
        req = urllib.request.Request(
            url, data=body,
            headers={"Content-Type": content_type})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body_json = json.loads(resp.read())
            if not body_json.get("ok"):
                desc = body_json.get("description", "")
                if "429" in str(desc) or "Too Many Requests" in desc:
                    self._retry_after[chat_id] = now + 30
                    return False
                if "403" in str(desc) or "blocked" in desc.lower():
                    return "blocked"
                return False
            return True
        except urllib.error.HTTPError as e:
            if e.code == 429:
                self._retry_after[chat_id] = now + 30
                return False
            if e.code == 403:
                return "blocked"
            return False
        except Exception:
            return False


def flush_outbox(db, sender: TelegramSender) -> dict:
    """Flush pending per-user alerts: photo first, then full text.

    Rate-limited to ~25 messages/second globally. Handles 429
    retry_after per chat and marks 403 (bot blocked) users as blocked.
    One user's failure never blocks another.

    Each outbox row is per (setup, user) with dedup key including
    chat_id, so restarts never resend and new users never receive old
    setups.

    Returns {"sent": n, "dry_run": n, "photo_sent": n, "text_sent": n,
             "blocked": n}.
    """
    sent = dry = photo_sent = text_sent = blocked = 0
    last_send_time = 0.0
    min_interval = 1.0 / 25.0  # ~25 msg/sec

    for row in db.pending_alerts():
        key = row["dedup_key"]
        message = row["message"]
        chart_blob = row["chart_blob"] if row["chart_blob"] is not None else None
        chat_id = row["chat_id"]
        already_photo = bool(row["photo_sent"]) if "photo_sent" in row.keys() else False
        already_text = bool(row["text_sent"]) if "text_sent" in row.keys() else False

        if sender.dry_run:
            if chart_blob is not None:
                path = f"/tmp/crt_alert_{key.replace(':', '_')}.png"
                with open(path, "wb") as f:
                    f.write(chart_blob)
                print(f"[dry-run chart] wrote {path} "
                      f"({len(chart_blob)} bytes)")
            print(f"[dry-run telegram -> {chat_id}]\n{message}\n")
            db.mark_dry_run(key)
            dry += 1
            continue

        # --- Rate limit: ~25 msg/sec globally ---
        now = time.time()
        elapsed = now - last_send_time
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        last_send_time = time.time()

        # --- Photo first ---
        photo_ok = True  # nothing to send if no chart
        if chart_blob is not None and not already_photo:
            try:
                caption = caption_setup_from_row(row)
                result = sender.send_photo(chat_id, chart_blob, caption)
                if result == "blocked" and chat_id:
                    db.mark_dry_run(key)
                    db.conn.execute(
                        "UPDATE users SET status='blocked' "
                        "WHERE telegram_chat_id=?", (chat_id,))
                    db.conn.commit()
                    blocked += 1
                    continue
                if result is True:
                    db.mark_photo_sent(key)
                    photo_sent += 1
                    photo_ok = True
                else:
                    photo_ok = False
            except Exception as e:  # noqa: BLE001
                print(f"[chart photo send failed] {key}: {e}")
                photo_ok = False

        # --- Text second ---
        text_ok = True
        if not already_text:
            try:
                result = sender.send(chat_id, message)
                if result == "blocked" and chat_id:
                    db.mark_dry_run(key)
                    db.conn.execute(
                        "UPDATE users SET status='blocked' "
                        "WHERE telegram_chat_id=?", (chat_id,))
                    db.conn.commit()
                    blocked += 1
                    continue
                if result is True:
                    db.mark_text_sent(key)
                    text_sent += 1
                    text_ok = True
                else:
                    text_ok = False
            except Exception as e:  # noqa: BLE001
                print(f"[text send failed] {key}: {e}")
                text_ok = False

        # --- Mark fully sent when both parts are done ---
        chart_required = chart_blob is not None
        if (not chart_required or photo_ok) and text_ok:
            db.mark_sent(key)
            sent += 1

    return {"sent": sent, "dry_run": dry,
            "photo_sent": photo_sent, "text_sent": text_sent,
            "blocked": blocked}


def caption_setup_from_row(row: sqlite3.Row) -> str:
    """Build a short caption from an outbox row for the photo.

    Used by flush_outbox when re-sending after a restart.
    """
    # The row message contains the full text alert; we extract the header
    # line and the CRH/EQ/CRL lines for a short caption.
    lines = row["message"].split("\n")
    header = lines[0] if lines else "CRT Alert"
    price_lines = [l for l in lines if l.startswith("CRH")]
    short = "\n".join([header] + price_lines[:3])
    if len(short) > 900:
        short = short[:900] + "..."
    return short


def format_fallback_notice(primary: str, fallback: str,
                           reason: str) -> str:
    """Notice when the bot falls back from primary to a fallback provider."""
    return (f"⚠️ <b>Data:</b> {primary} unavailable ({reason}). "
            f"Running on {fallback} fallback.")


def format_recovery_notice(primary: str) -> str:
    """Notice when the bot recovers back to the primary provider."""
    return f"🟢 <b>Data:</b> {primary} back online."

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import Setup

SCHEMA = """
CREATE TABLE IF NOT EXISTS setups (
    setup_key TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    direction TEXT NOT NULL,
    c1_open TEXT NOT NULL,
    c1_close TEXT NOT NULL,
    c2_open TEXT NOT NULL,
    c2_close_time TEXT NOT NULL,
    c3_open TEXT,
    c3_close_time TEXT,
    crh REAL, crl REAL, eq REAL,
    sweep_extreme REAL, sweep_depth_pct REAL, c2_close REAL,
    sweep_time TEXT, inside_candles INTEGER,
    tags TEXT, source TEXT, source_symbol TEXT,
    taken TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    status TEXT DEFAULT 'live',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts_outbox (
    dedup_key TEXT PRIMARY KEY,
    chat_id TEXT,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    chart_blob BLOB,
    photo_sent INTEGER NOT NULL DEFAULT 0,
    text_sent INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    dry_run_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    sent_at TEXT
);
CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS bars (
    symbol TEXT NOT NULL,
    open_time TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    spread REAL,
    source TEXT NOT NULL,
    source_symbol TEXT NOT NULL,
    interval_minutes INTEGER NOT NULL DEFAULT 15,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (symbol, open_time)
);
CREATE TABLE IF NOT EXISTS api_credits (
    utc_date TEXT NOT NULL,
    credits_used INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (utc_date)
);
CREATE TABLE IF NOT EXISTS provider_circuits (
    provider TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'closed',
    cooldown_until TEXT NOT NULL,
    failure_count INTEGER NOT NULL DEFAULT 0,
    last_failure_reason TEXT,
    last_failure_at TEXT
);
CREATE TABLE IF NOT EXISTS users (
    telegram_chat_id TEXT PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    plan TEXT NOT NULL DEFAULT 'free',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_pairs (
    telegram_chat_id TEXT NOT NULL,
    pair TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (telegram_chat_id, pair)
);
CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    plan TEXT NOT NULL,
    provider TEXT NOT NULL,
    provider_customer_id TEXT,
    provider_subscription_id TEXT,
    status TEXT NOT NULL,
    current_period_end TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self):
        self.conn.close()

    # -- setups ---------------------------------------------------------
    def save_setup(self, s: Setup) -> bool:
        """Insert setup; returns False if it already existed."""
        self._ensure_setups_columns()
        cur = self.conn.execute(
            """INSERT OR IGNORE INTO setups
               (setup_key, symbol, timeframe, direction, c1_open, c1_close,
                c2_open, c2_close_time, c3_open, c3_close_time,
                crh, crl, eq, sweep_extreme, sweep_depth_pct,
                c2_close, sweep_time, inside_candles, tags, source,
                source_symbol, taken, reason, status, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, '', '', ?, ?)""",
            (s.setup_key, s.symbol, s.timeframe, s.direction,
             s.c1_open.isoformat(), s.c1_close.isoformat(),
             s.c2_open.isoformat(), s.c2_close_time.isoformat(),
             s.c3_open.isoformat() if s.c3_open else None,
             s.c3_close_time.isoformat() if s.c3_close_time else None,
             s.crh, s.crl, s.eq,
             s.sweep_extreme, s.sweep_depth_pct, s.c2_close,
             s.sweep_time.isoformat() if s.sweep_time else None,
             s.inside_candles, json.dumps(s.tags), s.source,
             s.source_symbol, s.status, _now()))
        self.conn.commit()
        return cur.rowcount > 0

    def _ensure_setups_columns(self):
        """Add new columns to setups for existing databases."""
        cols = {row["name"] for row in self.conn.execute(
            "PRAGMA table_info(setups)")}
        if "status" not in cols:
            self.conn.execute(
                "ALTER TABLE setups ADD COLUMN status TEXT DEFAULT 'live'")
        if "c1_close" not in cols:
            self.conn.execute(
                "ALTER TABLE setups ADD COLUMN c1_close TEXT")
        if "c3_open" not in cols:
            self.conn.execute(
                "ALTER TABLE setups ADD COLUMN c3_open TEXT")
        if "c3_close_time" not in cols:
            self.conn.execute(
                "ALTER TABLE setups ADD COLUMN c3_close_time TEXT")
        self.conn.commit()

    def get_live_setups(self) -> list[sqlite3.Row]:
        """Return setups with status='live' (still potentially alertable)."""
        self._ensure_setups_columns()
        return self.conn.execute(
            "SELECT * FROM setups WHERE status='live' "
            "ORDER BY c2_close_time DESC").fetchall()

    def update_setup_status(self, setup_key: str, status: str,
                            reason: str | None = None):
        """Update a setup's status and optional reason."""
        self._ensure_setups_columns()
        if reason is not None:
            self.conn.execute(
                "UPDATE setups SET status=?, reason=? WHERE setup_key=?",
                (status, reason, setup_key))
        else:
            self.conn.execute(
                "UPDATE setups SET status=? WHERE setup_key=?",
                (status, setup_key))
        self.conn.commit()

    def list_setups(self, limit: int = 200) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM setups ORDER BY c2_close_time DESC LIMIT ?",
            (limit,)).fetchall()

    # -- alert outbox (persistent dedup across restarts) ----------------
    def enqueue_alert(self, dedup_key: str, kind: str, message: str,
                      chart_blob: bytes | None = None,
                      chat_id: str | None = None) -> bool:
        """Queue an alert exactly once per chat_id. False = already queued."""
        self._ensure_outbox_columns()
        full_key = f"{chat_id}:{dedup_key}" if chat_id else dedup_key
        cur = self.conn.execute(
            """INSERT OR IGNORE INTO alerts_outbox
               (dedup_key, chat_id, kind, message, chart_blob, status, created_at)
               VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
            (full_key, chat_id, kind, message, chart_blob, _now()))
        self.conn.commit()
        return cur.rowcount > 0

    def _ensure_outbox_columns(self):
        """Add new columns to alerts_outbox for existing databases."""
        cols = {row["name"] for row in self.conn.execute(
            "PRAGMA table_info(alerts_outbox)")}
        if "chart_blob" not in cols:
            self.conn.execute("ALTER TABLE alerts_outbox ADD COLUMN chart_blob BLOB")
        if "photo_sent" not in cols:
            self.conn.execute("ALTER TABLE alerts_outbox ADD COLUMN photo_sent INTEGER NOT NULL DEFAULT 0")
        if "text_sent" not in cols:
            self.conn.execute("ALTER TABLE alerts_outbox ADD COLUMN text_sent INTEGER NOT NULL DEFAULT 0")
        if "chat_id" not in cols:
            self.conn.execute("ALTER TABLE alerts_outbox ADD COLUMN chat_id TEXT")
        self.conn.commit()

    def pending_alerts(self, chat_id: str | None = None) -> list[sqlite3.Row]:
        """Return pending alerts, optionally filtered by chat_id."""
        self._ensure_outbox_columns()
        if chat_id is not None:
            return self.conn.execute(
                "SELECT * FROM alerts_outbox WHERE status='pending' "
                "AND chat_id = ? "
                "ORDER BY created_at",
                (chat_id,)).fetchall()
        return self.conn.execute(
            "SELECT * FROM alerts_outbox WHERE status='pending' "
            "ORDER BY created_at").fetchall()

    def mark_sent(self, dedup_key: str):
        self.conn.execute(
            "UPDATE alerts_outbox SET status='sent', sent_at=? "
            "WHERE dedup_key=?", (_now(), dedup_key))
        self.conn.commit()

    def mark_photo_sent(self, dedup_key: str):
        self.conn.execute(
            "UPDATE alerts_outbox SET photo_sent=1 "
            "WHERE dedup_key=?", (dedup_key,))
        self.conn.commit()

    def mark_text_sent(self, dedup_key: str):
        self.conn.execute(
            "UPDATE alerts_outbox SET text_sent=1 "
            "WHERE dedup_key=?", (dedup_key,))
        self.conn.commit()

    def mark_dry_run(self, dedup_key: str):
        # Dry-run does NOT consume the alert: it stays pending so a later
        # live run can still send it once.
        self.conn.execute(
            "UPDATE alerts_outbox SET dry_run_count=dry_run_count+1 "
            "WHERE dedup_key=?", (dedup_key,))
        self.conn.commit()

    def alert_exists(self, dedup_key: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM alerts_outbox WHERE dedup_key=?",
            (dedup_key,)).fetchone()
        return row is not None

    # -- key/value state --------------------------------------------------
    def set_state(self, key: str, value: str):
        self.conn.execute(
            "INSERT INTO state(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        self.conn.commit()

    def get_state(self, key: str):
        row = self.conn.execute(
            "SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    # -- cached bars ------------------------------------------------------
    def save_bars(self, symbol: str, bars: list) -> int:
        """Upsert intraday bars into the cache. Returns rows written.

        Uses INSERT OR IGNORE so that fallback-provider bars never
        overwrite primary-provider data for the same timestamp.
        Primary data is always preferred when both exist.
        """
        self._ensure_bars_columns()
        now = _now()
        rows = 0
        for b in bars:
            cur = self.conn.execute(
                """INSERT OR IGNORE INTO bars
                   (symbol, open_time, open, high, low, close, spread,
                    source, source_symbol, interval_minutes, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (symbol, b.open_time.isoformat(), b.open, b.high, b.low,
                 b.close, b.spread, b.source_symbol, b.source_symbol,
                 b.interval_minutes, now))
            if cur.rowcount > 0:
                rows += 1
        self.conn.commit()
        return rows

    def _ensure_bars_columns(self):
        """Add bars table columns for existing databases (idempotent)."""
        # bars table is created in SCHEMA; this is a no-op guard.
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS bars ("
            "symbol TEXT NOT NULL, open_time TEXT NOT NULL,"
            " open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,"
            " close REAL NOT NULL, spread REAL, source TEXT NOT NULL,"
            " source_symbol TEXT NOT NULL, interval_minutes INTEGER NOT NULL DEFAULT 15,"
            " updated_at TEXT NOT NULL, PRIMARY KEY (symbol, open_time))")
        self.conn.commit()

    def get_cached_bars(self, symbol: str, start: datetime,
                        end: datetime) -> list:
        """Return cached bars for `symbol` in [start, end], chronological."""
        self._ensure_bars_columns()
        rows = self.conn.execute(
            """SELECT open_time, open, high, low, close, spread,
                      source_symbol, interval_minutes
                 FROM bars
                WHERE symbol = ? AND open_time >= ? AND open_time <= ?
                ORDER BY open_time""",
            (symbol, start.isoformat(), end.isoformat())).fetchall()
        from .models import Bar
        from datetime import timezone
        return [Bar(
            symbol=symbol,
            open_time=datetime.fromisoformat(r["open_time"]).replace(tzinfo=timezone.utc),
            open=r["open"], high=r["high"], low=r["low"], close=r["close"],
            spread=r["spread"],
            source_symbol=r["source_symbol"],
            interval_minutes=r["interval_minutes"]) for r in rows]

    def get_cached_extent(self, symbol: str):
        """Return (min_open_time, max_open_time) cached for symbol, or (None, None)."""
        self._ensure_bars_columns()
        row = self.conn.execute(
            """SELECT MIN(open_time) as mn, MAX(open_time) as mx
                 FROM bars WHERE symbol = ?""", (symbol,)).fetchone()
        if row is None or row["mn"] is None:
            return None, None
        from datetime import timezone
        return (datetime.fromisoformat(row["mn"]).replace(tzinfo=timezone.utc),
                datetime.fromisoformat(row["mx"]).replace(tzinfo=timezone.utc))

    def prune_bars(self, keep_days: int, buffer_days: int = 7) -> int:
        """Delete cached bars older than keep_days + buffer_days from now.
        Returns rows deleted."""
        self._ensure_bars_columns()
        cutoff = (datetime.now(timezone.utc)
                  - timedelta(days=keep_days + buffer_days)).isoformat()
        cur = self.conn.execute(
            "DELETE FROM bars WHERE open_time < ?", (cutoff,))
        self.conn.commit()
        return cur.rowcount

    # -- API credit tracking ---------------------------------------------
    def record_api_credits(self, utc_date: str, count: int = 1):
        """Increment credits used for a UTC date."""
        self.conn.execute(
            """INSERT INTO api_credits (utc_date, credits_used)
               VALUES (?, ?)
               ON CONFLICT(utc_date) DO UPDATE SET credits_used = credits_used + ?""",
            (utc_date, count, count))
        self.conn.commit()

    def get_api_credits(self, utc_date: str) -> int:
        """Return credits used so far on a UTC date."""
        row = self.conn.execute(
            "SELECT credits_used FROM api_credits WHERE utc_date = ?",
            (utc_date,)).fetchone()
        return row["credits_used"] if row else 0

    # -- Provider circuit breaker ----------------------------------------
    def get_circuit(self, provider: str) -> dict | None:
        """Return circuit state for a provider, or None if none exists."""
        self._ensure_circuits_columns()
        row = self.conn.execute(
            "SELECT * FROM provider_circuits WHERE provider = ?",
            (provider,)).fetchone()
        if row is None:
            return None
        return {
            "provider": row["provider"],
            "state": row["state"],
            "cooldown_until": row["cooldown_until"],
            "failure_count": row["failure_count"],
            "last_failure_reason": row["last_failure_reason"],
            "last_failure_at": row["last_failure_at"],
        }

    def _ensure_circuits_columns(self):
        """Create provider_circuits table if missing (idempotent)."""
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS provider_circuits ("
            "provider TEXT PRIMARY KEY,"
            " state TEXT NOT NULL DEFAULT 'closed',"
            " cooldown_until TEXT NOT NULL,"
            " failure_count INTEGER NOT NULL DEFAULT 0,"
            " last_failure_reason TEXT,"
            " last_failure_at TEXT)")
        self.conn.commit()

    def is_circuit_open(self, provider: str, now: datetime) -> bool:
        """Return True if the provider's circuit is open (cooldown active)."""
        circuit = self.get_circuit(provider)
        if circuit is None:
            return False
        if circuit["state"] == "closed":
            return False
        cooldown = datetime.fromisoformat(circuit["cooldown_until"])
        if cooldown.tzinfo is None:
            cooldown = cooldown.replace(tzinfo=timezone.utc)
        if now >= cooldown:
            # Cooldown expired: move to half_open for next attempt
            self.conn.execute(
                "UPDATE provider_circuits SET state='half_open' "
                "WHERE provider = ?", (provider,))
            self.conn.commit()
            return False
        return True

    def record_failure(self, provider: str, reason: str,
                       cooldown_seconds: int, now: datetime,
                       max_cooldown_seconds: int = 3600):
        """Record a failure and open/reopen the circuit with cooldown."""
        self._ensure_circuits_columns()
        circuit = self.get_circuit(provider)
        if circuit is None:
            failure_count = 1
        else:
            failure_count = circuit["failure_count"] + 1
        # Exponential backoff, capped at max_cooldown_seconds
        cooldown = min(cooldown_seconds * (2 ** (failure_count - 1)),
                       max_cooldown_seconds)
        cooldown_until = (now + timedelta(seconds=cooldown)).isoformat()
        self.conn.execute(
            """INSERT INTO provider_circuits
               (provider, state, cooldown_until, failure_count,
                last_failure_reason, last_failure_at)
               VALUES (?, 'open', ?, ?, ?, ?)
               ON CONFLICT(provider) DO UPDATE SET
               state='open', cooldown_until=excluded.cooldown_until,
               failure_count=excluded.failure_count,
               last_failure_reason=excluded.last_failure_reason,
               last_failure_at=excluded.last_failure_at""",
            (provider, cooldown_until, failure_count, reason,
             now.isoformat()))
        self.conn.commit()

    def close_circuit(self, provider: str, now: datetime):
        """Close the circuit (provider succeeded)."""
        self._ensure_circuits_columns()
        self.conn.execute(
            """INSERT INTO provider_circuits
               (provider, state, cooldown_until, failure_count)
               VALUES (?, 'closed', ?, 0)
               ON CONFLICT(provider) DO UPDATE SET
               state='closed', cooldown_until=excluded.cooldown_until,
               failure_count=0""",
            (provider, now.isoformat()))
        self.conn.commit()

    # -- Users -----------------------------------------------------------
    def _ensure_user_columns(self):
        """Create users / user_pairs tables if missing (idempotent)."""
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS users ("
            "telegram_chat_id TEXT PRIMARY KEY,"
            " username TEXT,"
            " first_name TEXT,"
            " plan TEXT NOT NULL DEFAULT 'free',"
            " status TEXT NOT NULL DEFAULT 'active',"
            " created_at TEXT NOT NULL,"
            " last_seen_at TEXT NOT NULL)")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS user_pairs ("
            "telegram_chat_id TEXT NOT NULL,"
            " pair TEXT NOT NULL,"
            " enabled INTEGER NOT NULL DEFAULT 1,"
            " PRIMARY KEY (telegram_chat_id, pair))")
        self.conn.commit()

    def _ensure_user_pairs_columns(self):
        self._ensure_user_columns()

    # -- Alert outbox with per-user dedup --------------------------------
    def enqueue_alert(self, dedup_key: str, kind: str, message: str,
                      chart_blob: bytes | None = None,
                      chat_id: str | None = None) -> bool:
        """Queue an alert exactly once per chat_id. False = already queued."""
        self._ensure_outbox_columns()
        full_key = f"{chat_id}:{dedup_key}" if chat_id else dedup_key
        cur = self.conn.execute(
            """INSERT OR IGNORE INTO alerts_outbox
               (dedup_key, kind, message, chart_blob, status, created_at)
               VALUES (?, ?, ?, ?, 'pending', ?)""",
            (full_key, kind, message, chart_blob, _now()))
        self.conn.commit()
        return cur.rowcount > 0

    def pending_alerts(self, chat_id: str | None = None) -> list[sqlite3.Row]:
        """Return pending alerts, optionally filtered by chat_id."""
        self._ensure_outbox_columns()
        if chat_id is not None:
            prefix = f"{chat_id}:"
            return self.conn.execute(
                "SELECT * FROM alerts_outbox WHERE status='pending' "
                "AND dedup_key LIKE ? "
                "ORDER BY created_at",
                (prefix + "%",)).fetchall()
        return self.conn.execute(
            "SELECT * FROM alerts_outbox WHERE status='pending' "
            "ORDER BY created_at").fetchall()

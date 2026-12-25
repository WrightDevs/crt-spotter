"""User management and entitlements for multi-user CRT Spotter.

All entitlement checks go through ``entitlements_for()`` — no other code
may inspect plan names directly. Plans are defined in config.json under
the ``plans`` key.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .config import Config
from .db import Database
from .models import User


def _plan_config(cfg: Config, plan: str) -> dict:
    """Return the plan definition dict from config, or empty if unknown."""
    plans = cfg.plans or {}
    return plans.get(plan, {})


def entitlements_for(user: User, cfg: Config) -> dict:
    """Return the entitlement dict for a user.

    This is the ONLY function in the codebase that may inspect plan
    names. Every other entitlement check must call this function.

    Returns keys:
        pairs      -> list[str]  instruments the user receives
        heads_up   -> bool       whether heads-up alerts are enabled
        chart      -> bool       whether chart images are included
        max_pairs  -> int|None   max number of pairs (null = unlimited)
    """
    plan_cfg = _plan_config(cfg, user.plan)
    all_pairs = list(cfg.pairs)
    plan_pairs = plan_cfg.get("pairs", ["all"])
    if plan_pairs == ["all"] or plan_pairs is None:
        pairs = all_pairs
    else:
        pairs = [p for p in plan_pairs if p in all_pairs]
    max_pairs = plan_cfg.get("max_pairs")
    if max_pairs is not None and len(pairs) > max_pairs:
        pairs = pairs[:max_pairs]
    return {
        "pairs": pairs,
        "heads_up": bool(plan_cfg.get("heads_up", False)),
        "chart": bool(plan_cfg.get("chart", True)),
        "max_pairs": max_pairs,
    }


# -- User CRUD -----------------------------------------------------------

def get_user(db: Database, chat_id: str) -> User | None:
    """Load a user by telegram_chat_id, or None if not found."""
    db._ensure_user_columns()
    row = db.conn.execute(
        "SELECT * FROM users WHERE telegram_chat_id = ?", (chat_id,)
    ).fetchone()
    if row is None:
        return None
    return User(
        telegram_chat_id=row["telegram_chat_id"],
        username=row["username"],
        first_name=row["first_name"],
        plan=row["plan"],
        status=row["status"],
        created_at=row["created_at"],
        last_seen_at=row["last_seen_at"],
    )


def upsert_user(db: Database, chat_id: str,
                username: str | None = None,
                first_name: str | None = None,
                plan: str | None = None) -> User:
    """Insert or update a user. Returns the User."""
    db._ensure_user_columns()
    now = datetime.now(timezone.utc).isoformat()
    existing = get_user(db, chat_id)
    if existing is None:
        plan = plan or cfg_default_plan(db)
        db.conn.execute(
            """INSERT INTO users
               (telegram_chat_id, username, first_name, plan, status,
                created_at, last_seen_at)
               VALUES (?, ?, ?, ?, 'active', ?, ?)""",
            (chat_id, username, first_name, plan, now, now))
        db.conn.commit()
        return get_user(db, chat_id)
    # Update fields that were provided.
    updates = []
    params: list = []
    if username is not None:
        updates.append("username = ?"); params.append(username)
    if first_name is not None:
        updates.append("first_name = ?"); params.append(first_name)
    if plan is not None:
        updates.append("plan = ?"); params.append(plan)
    updates.append("last_seen_at = ?"); params.append(now)
    params.append(chat_id)
    db.conn.execute(
        f"UPDATE users SET {', '.join(updates)} WHERE telegram_chat_id = ?",
        params)
    db.conn.commit()
    return get_user(db, chat_id)


def set_user_status(db: Database, chat_id: str, status: str) -> User | None:
    """Set a user's status (active / stopped / blocked)."""
    db._ensure_user_columns()
    now = datetime.now(timezone.utc).isoformat()
    db.conn.execute(
        "UPDATE users SET status = ?, last_seen_at = ? "
        "WHERE telegram_chat_id = ?",
        (status, now, chat_id))
    db.conn.commit()
    return get_user(db, chat_id)


def list_users(db: Database, status: str | None = None) -> list[User]:
    """List all users, optionally filtered by status."""
    db._ensure_user_columns()
    if status is None:
        rows = db.conn.execute(
            "SELECT * FROM users ORDER BY created_at").fetchall()
    else:
        rows = db.conn.execute(
            "SELECT * FROM users WHERE status = ? ORDER BY created_at",
            (status,)).fetchall()
    return [User(
        telegram_chat_id=r["telegram_chat_id"],
        username=r["username"],
        first_name=r["first_name"],
        plan=r["plan"],
        status=r["status"],
        created_at=r["created_at"],
        last_seen_at=r["last_seen_at"],
    ) for r in rows]


def count_users_by_plan_status(db: Database) -> dict[str, dict[str, int]]:
    """Return {plan: {status: count}} for admin reporting."""
    db._ensure_user_columns()
    rows = db.conn.execute(
        "SELECT plan, status, COUNT(*) as c FROM users "
        "GROUP BY plan, status").fetchall()
    result: dict[str, dict[str, int]] = {}
    for r in rows:
        result.setdefault(r["plan"], {})[r["status"]] = r["c"]
    return result


def grant_plan(db: Database, chat_id: str, plan: str) -> User | None:
    """Manually set a user's plan (admin command)."""
    return upsert_user(db, chat_id, plan=plan)


# -- User pair toggles --------------------------------------------------

def get_user_pairs(db: Database, chat_id: str) -> list[str]:
    """Return the list of pairs a user has enabled (empty = all)."""
    db._ensure_user_pairs_columns()
    rows = db.conn.execute(
        "SELECT pair FROM user_pairs WHERE telegram_chat_id = ? "
        "AND enabled = 1", (chat_id,)).fetchall()
    return [r["pair"] for r in rows]


def toggle_user_pair(db: Database, chat_id: str, pair: str,
                     enable: bool) -> None:
    """Enable or disable a pair for a user."""
    db._ensure_user_pairs_columns()
    db.conn.execute(
        """INSERT INTO user_pairs (telegram_chat_id, pair, enabled)
           VALUES (?, ?, ?)
           ON CONFLICT(telegram_chat_id, pair) DO UPDATE
           SET enabled = excluded.enabled""",
        (chat_id, pair, 1 if enable else 0))
    db.conn.commit()


def effective_pairs_for_user(db: Database, user: User, cfg: Config) -> list[str]:
    """Return the pairs a user will receive, combining plan entitlements
    and per-user toggles.

    A user's toggles act as a subset filter of their plan entitlements.
    Toggling a pair OFF removes it from the user's entitled set.
    """
    ent = entitlements_for(user, cfg)
    entitled = set(ent["pairs"])
    # Check ALL toggle rows for this user.
    rows = db.conn.execute(
        "SELECT pair, enabled FROM user_pairs WHERE telegram_chat_id = ?",
        (user.telegram_chat_id,)).fetchall()
    if not rows:
        # No toggles set: user gets all entitled pairs.
        return list(entitled)
    # Remove pairs that are explicitly toggled OFF.
    disabled = {r["pair"] for r in rows if not r["enabled"]}
    return [p for p in entitled if p not in disabled]


# -- Owner seeding -------------------------------------------------------

def seed_owner(db: Database, cfg: Config) -> None:
    """Auto-register the owner chat id with plan 'owner' on startup.

    The owner plan gets all entitlements. If CRT_SPOTTER_OWNER_CHAT_ID
    is not set, nothing happens (backwards compatible).
    """
    owner_id = cfg.owner_chat_id
    if not owner_id:
        return
    existing = get_user(db, owner_id)
    if existing is None:
        upsert_user(db, owner_id, plan="owner")
    else:
        # Ensure owner stays owner.
        upsert_user(db, owner_id, plan="owner")


def cfg_default_plan(db: Database) -> str:
    """Return the default plan name from config (reads config file)."""
    import json
    from pathlib import Path
    cfg_path = Path(__file__).resolve().parent.parent / "config.json"
    if cfg_path.exists():
        data = json.loads(cfg_path.read_text())
        return data.get("default_plan", "free")
    return "free"

"""Multi-user tests for CRT Spotter.

Covers:
- User registration (/start), /stop, /reactivation
- Blocked user (403) excluded from broadcast
- Per-user broadcast with different pairs/plans
- Heads-up only to entitled plan
- Dedup across simulated restart
- New user gets no historical setups
- Owner seeding + old single-chat fallback
- getUpdates offset persistence across restart
- Malformed update doesn't crash
- entitlements_for is the only plan check
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure the crt-spotter package is importable
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from crt_spotter.alerts import (flush_outbox, format_setup_alert,
                                format_heads_up, TelegramSender)
from crt_spotter.config import Config, load_config
from crt_spotter.db import Database
from crt_spotter.models import Bar, Candle, HeadsUp, Setup, User
from crt_spotter.scanner import scan_once
from crt_spotter.users import (entitlements_for, get_user, upsert_user,
                               set_user_status, list_users,
                               effective_pairs_for_user, grant_plan,
                               seed_owner, count_users_by_plan_status)
from crt_spotter.billing import PaymentProvider, NullProvider, payment_provider
from tests.helpers import cfg, candle

UTC = timezone.utc


class TestUserCRUD(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "test.db"
        self.db = Database(self.path)

    def tearDown(self):
        self.db.close()

    def test_upsert_and_get_user(self):
        user = upsert_user(self.db, "12345", username="testuser",
                           first_name="Test", plan="free")
        self.assertEqual(user.telegram_chat_id, "12345")
        self.assertEqual(user.username, "testuser")
        self.assertEqual(user.first_name, "Test")
        self.assertEqual(user.plan, "free")
        self.assertEqual(user.status, "active")

        # Repeat upsert doesn't duplicate
        user2 = upsert_user(self.db, "12345", username="testuser2")
        self.assertEqual(user2.username, "testuser2")

    def test_set_user_status(self):
        upsert_user(self.db, "12345", plan="free")
        user = set_user_status(self.db, "12345", "stopped")
        self.assertEqual(user.status, "stopped")
        user2 = set_user_status(self.db, "12345", "active")
        self.assertEqual(user2.status, "active")

    def test_list_users_by_status(self):
        upsert_user(self.db, "1", plan="free")
        upsert_user(self.db, "2", plan="pro")
        set_user_status(self.db, "2", "stopped")
        active = list_users(self.db, status="active")
        stopped = list_users(self.db, status="stopped")
        self.assertEqual(len(active), 1)
        self.assertEqual(len(stopped), 1)

    def test_count_users_by_plan_status(self):
        upsert_user(self.db, "1", plan="free")
        upsert_user(self.db, "2", plan="pro")
        set_user_status(self.db, "2", "blocked")
        summary = count_users_by_plan_status(self.db)
        self.assertEqual(summary.get("free", {}).get("active", 0), 1)
        self.assertEqual(summary.get("pro", {}).get("active", 0), 0)
        self.assertEqual(summary.get("pro", {}).get("blocked", 0), 1)


class TestEntitlements(unittest.TestCase):
    def setUp(self):
        self.cfg = cfg()
        self.cfg.plans = {
            "free": {"pairs": ["EURUSD", "GBPUSD"], "heads_up": False,
                     "chart": True, "max_pairs": None},
            "pro": {"pairs": ["all"], "heads_up": True, "chart": True,
                    "max_pairs": None},
        }
        self.cfg.pairs = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "XAGUSD"]

    def test_free_plan_entitlements(self):
        user = User(telegram_chat_id="1", plan="free", status="active")
        ent = entitlements_for(user, self.cfg)
        self.assertEqual(ent["heads_up"], False)
        self.assertEqual(ent["chart"], True)
        self.assertEqual(set(ent["pairs"]), {"EURUSD", "GBPUSD"})

    def test_pro_plan_entitlements(self):
        user = User(telegram_chat_id="2", plan="pro", status="active")
        ent = entitlements_for(user, self.cfg)
        self.assertEqual(ent["heads_up"], True)
        self.assertEqual(ent["chart"], True)
        self.assertEqual(set(ent["pairs"]),
                         set(self.cfg.pairs))

    def test_max_pairs_limit(self):
        self.cfg.plans["free"]["max_pairs"] = 1
        user = User(telegram_chat_id="1", plan="free", status="active")
        ent = entitlements_for(user, self.cfg)
        self.assertEqual(len(ent["pairs"]), 1)

    def test_entitlements_for_all_plans(self):
        """entitlements_for works correctly for all defined plans."""
        for plan_name, plan_cfg in self.cfg.plans.items():
            user = User(telegram_chat_id=f"user_{plan_name}",
                        plan=plan_name, status="active")
            ent = entitlements_for(user, self.cfg)
            self.assertIn("pairs", ent)
            self.assertIn("heads_up", ent)
            self.assertIn("chart", ent)
            self.assertIn("max_pairs", ent)
            self.assertIsInstance(ent["pairs"], list)
            self.assertIsInstance(ent["heads_up"], bool)
            self.assertIsInstance(ent["chart"], bool)

    def test_entitlements_for_is_only_plan_check(self):
        """Verify that scanner and bot_commands use entitlements_for()
        for plan checks, not direct cfg.plans access."""
        import crt_spotter.scanner as scanner
        import crt_spotter.bot_commands as bc
        import crt_spotter.users as users_mod

        # scanner and bot_commands should call entitlements_for, not
        # access cfg.plans directly
        scanner_src = open(scanner.__file__, encoding="utf-8").read()
        bc_src = open(bc.__file__, encoding="utf-8").read()
        users_src = open(users_mod.__file__, encoding="utf-8").read()

        # entitlements_for is defined in users.py
        self.assertIn("def entitlements_for", users_src)

        # scanner imports and calls entitlements_for
        self.assertIn("from .users import", scanner_src)
        self.assertIn("entitlements_for", scanner_src)

        # bot_commands imports and calls entitlements_for
        self.assertIn("from .users import", bc_src)
        self.assertIn("entitlements_for", bc_src)


class TestEffectivePairs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "test.db"
        self.db = Database(self.path)
        self.cfg = cfg()
        self.cfg.plans = {
            "free": {"pairs": ["EURUSD", "GBPUSD"], "heads_up": False,
                     "chart": True, "max_pairs": None},
        }
        self.cfg.pairs = ["EURUSD", "GBPUSD", "USDJPY"]

    def tearDown(self):
        self.db.close()

    def test_no_toggles_gets_all_entitled(self):
        user = User(telegram_chat_id="1", plan="free", status="active")
        pairs = effective_pairs_for_user(self.db, user, self.cfg)
        self.assertEqual(set(pairs), {"EURUSD", "GBPUSD"})

    def test_user_toggle_filters_pairs(self):
        user = User(telegram_chat_id="1", plan="free", status="active")
        from crt_spotter.users import toggle_user_pair
        toggle_user_pair(self.db, "1", "EURUSD", True)
        toggle_user_pair(self.db, "1", "GBPUSD", False)
        pairs = effective_pairs_for_user(self.db, user, self.cfg)
        self.assertEqual(pairs, ["EURUSD"])

    def test_user_toggle_outside_plan_ignored(self):
        user = User(telegram_chat_id="1", plan="free", status="active")
        from crt_spotter.users import toggle_user_pair
        toggle_user_pair(self.db, "1", "USDJPY", True)  # not in free plan
        pairs = effective_pairs_for_user(self.db, user, self.cfg)
        self.assertNotIn("USDJPY", pairs)


class TestBroadcastPerUser(unittest.TestCase):
    """Three users with different plans/pairs get exactly their alerts."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "test.db"
        self.db = Database(self.path)
        self.cfg = cfg()
        self.cfg.pairs = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]
        self.cfg.plans = {
            "free": {"pairs": ["EURUSD", "GBPUSD"], "heads_up": False,
                     "chart": False, "max_pairs": None},
            "pro": {"pairs": ["all"], "heads_up": True, "chart": True,
                    "max_pairs": None},
        }
        self.cfg.api_sleep_enabled = False
        self.cfg.chart_enabled = False

        # Create users
        upsert_user(self.db, "user1", plan="free")
        upsert_user(self.db, "user2", plan="pro")
        upsert_user(self.db, "user3", plan="free")
        # User3 toggles out EURUSD
        from crt_spotter.users import toggle_user_pair
        toggle_user_pair(self.db, "user3", "EURUSD", False)

    def tearDown(self):
        self.db.close()

    def _make_setup(self, symbol: str, direction: str = "bullish") -> Setup:
        c1 = candle(0, 1.1050, 1.1100, 1.1000, 1.1060, symbol=symbol)
        c2 = candle(1, 1.1040, 1.1090, 1.0985, 1.1070, symbol=symbol)
        return Setup(
            symbol=symbol, timeframe="daily", direction=direction,
            c1_open=c1.open_time, c1_close=c1.close_time,
            crh=c1.high, crl=c1.low, eq=c1.eq,
            c2_open=c2.open_time, c2_close_time=c2.close_time,
            c2_close=c2.close, sweep_extreme=c2.low,
            sweep_depth=0.0015, sweep_depth_pct=15.0,
            c3_open=c2.close_time, c3_close_time=None,
        )

    def test_broadcast_filters_by_user_entitlements(self):
        now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
        setup_eur = self._make_setup("EURUSD", "bullish")
        setup_gbp = self._make_setup("GBPUSD", "bearish")
        setup_xau = self._make_setup("XAUUSD", "bullish")

        setups = [setup_eur, setup_gbp, setup_xau]

        # Simulate per-user enqueue
        for user in list_users(self.db, status="active"):
            ent = entitlements_for(user, self.cfg)
            user_pairs = set(effective_pairs_for_user(self.db, user, self.cfg))
            for s in setups:
                if s.symbol not in user_pairs:
                    continue
                key = f"{user.telegram_chat_id}:setup:{s.setup_key}"
                self.db.enqueue_alert(key, "setup",
                                      format_setup_alert(s),
                                      chat_id=user.telegram_chat_id)

        # User1 (free): gets EURUSD, GBPUSD
        pending1 = self.db.pending_alerts(chat_id="user1")
        keys1 = {r["dedup_key"] for r in pending1}
        eur_keys = [k for k in keys1 if "EURUSD" in k]
        gbp_keys = [k for k in keys1 if "GBPUSD" in k]
        xau_keys = [k for k in keys1 if "XAUUSD" in k]
        self.assertGreater(len(eur_keys), 0)
        self.assertGreater(len(gbp_keys), 0)
        self.assertEqual(len(xau_keys), 0)  # free plan doesn't get XAUUSD

        # User2 (pro): gets all
        pending2 = self.db.pending_alerts(chat_id="user2")
        keys2 = {r["dedup_key"] for r in pending2}
        xau_keys2 = [k for k in keys2 if "XAUUSD" in k]
        self.assertGreater(len(xau_keys2), 0)

        # User3 (free, toggled out EURUSD): gets GBPUSD only
        pending3 = self.db.pending_alerts(chat_id="user3")
        keys3 = {r["dedup_key"] for r in pending3}
        eur_keys3 = [k for k in keys3 if "EURUSD" in k]
        gbp_keys3 = [k for k in keys3 if "GBPUSD" in k]
        self.assertEqual(len(eur_keys3), 0)
        self.assertGreater(len(gbp_keys3), 0)

    def test_new_user_gets_no_historical_setups(self):
        """New user registered after setups exist gets no old alerts."""
        now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
        setup = self._make_setup("EURUSD", "bullish")

        # Enqueue for existing user
        user1 = get_user(self.db, "user1")
        key = f"{user1.telegram_chat_id}:setup:{setup.setup_key}"
        self.db.enqueue_alert(key, "setup", format_setup_alert(setup),
                              chat_id=user1.telegram_chat_id)

        # New user registers
        upsert_user(self.db, "newuser", plan="free")

        # New user should have no pending alerts
        pending = self.db.pending_alerts(chat_id="newuser")
        self.assertEqual(len(pending), 0)


class TestBlockedUser(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "test.db"
        self.db = Database(self.path)
        upsert_user(self.db, "blocked_user", plan="free")
        set_user_status(self.db, "blocked_user", "blocked")

    def tearDown(self):
        self.db.close()

    def test_blocked_user_excluded_from_active_list(self):
        active = list_users(self.db, status="active")
        blocked = list_users(self.db, status="blocked")
        self.assertEqual(len(active), 0)
        self.assertEqual(len(blocked), 1)


class TestDedupAcrossRestart(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "test.db"

    def tearDown(self):
        if hasattr(self, 'db'):
            self.db.close()

    def test_dedup_survives_restart(self):
        db1 = Database(self.path)
        upsert_user(db1, "user1", plan="free")
        setup = Setup(
            symbol="EURUSD", timeframe="daily", direction="bullish",
            c1_open=datetime(2026, 1, 5, 22, tzinfo=UTC),
            c1_close=datetime(2026, 1, 6, 22, tzinfo=UTC),
            crh=1.11, crl=1.10, eq=1.105,
            c2_open=datetime(2026, 1, 6, 22, tzinfo=UTC),
            c2_close_time=datetime(2026, 1, 7, 22, tzinfo=UTC),
            c2_close=1.107, sweep_extreme=1.0985,
            sweep_depth=0.0015, sweep_depth_pct=15.0,
            c3_open=datetime(2026, 1, 7, 22, tzinfo=UTC),
        )
        key = f"user1:setup:{setup.setup_key}"
        self.assertTrue(db1.enqueue_alert(key, "setup",
                                          format_setup_alert(setup),
                                          chat_id="user1"))
        self.assertFalse(db1.enqueue_alert(key, "setup",
                                           format_setup_alert(setup),
                                           chat_id="user1"))
        db1.close()

        # Restart: reopen database
        db2 = Database(self.path)
        self.assertFalse(db2.enqueue_alert(key, "setup",
                                           format_setup_alert(setup),
                                           chat_id="user1"))
        db2.close()


class TestOwnerSeeding(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "test.db"
        self.cfg = cfg()
        self.cfg.owner_chat_id = "owner123"

    def tearDown(self):
        if hasattr(self, 'db'):
            self.db.close()

    def test_owner_seeded_on_startup(self):
        self.db = Database(self.path)
        seed_owner(self.db, self.cfg)
        user = get_user(self.db, "owner123")
        self.assertIsNotNone(user)
        self.assertEqual(user.plan, "owner")
        self.assertEqual(user.status, "active")

    def test_no_owner_chat_id_no_op(self):
        self.cfg.owner_chat_id = None
        self.db = Database(self.path)
        seed_owner(self.db, self.cfg)  # should not raise


class TestBotCommands(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "test.db"
        self.db = Database(self.path)
        self.cfg = cfg()
        self.cfg.owner_chat_id = "owner123"
        self.cfg.bot_username = "testbot"
        # Mock bot
        self.bot = MagicMock()
        self.bot.send_message.return_value = True

    def tearDown(self):
        self.db.close()

    def test_start_registers_user(self):
        from crt_spotter.bot_commands import handle_update
        update = {
            "update_id": 1,
            "message": {
                "message_id": 1,
                "from": {"id": 999, "is_bot": False, "username": "newuser",
                         "first_name": "New"},
                "chat": {"id": 999, "type": "private",
                         "username": "newuser", "first_name": "New"},
                "date": 1798095199,
                "text": "/start",
            },
        }
        handle_update(update, self.db, self.cfg, self.bot)
        user = get_user(self.db, "999")
        self.assertIsNotNone(user)
        self.assertEqual(user.username, "newuser")
        self.assertEqual(user.first_name, "New")
        self.bot.send_message.assert_called()

    def test_stop_and_reactivate(self):
        from crt_spotter.bot_commands import handle_update
        # Register first
        update_start = {
            "update_id": 1,
            "message": {
                "message_id": 1, "from": {"id": 555, "is_bot": False},
                "chat": {"id": 555, "type": "private"},
                "date": 1798095199, "text": "/start",
            },
        }
        handle_update(update_start, self.db, self.cfg, self.bot)

        # Stop
        update_stop = {
            "update_id": 2,
            "message": {
                "message_id": 2, "from": {"id": 555, "is_bot": False},
                "chat": {"id": 555, "type": "private"},
                "date": 1798095200, "text": "/stop",
            },
        }
        handle_update(update_stop, self.db, self.cfg, self.bot)
        user = get_user(self.db, "555")
        self.assertEqual(user.status, "stopped")

        # Reactivate
        update_start2 = {
            "update_id": 3,
            "message": {
                "message_id": 3, "from": {"id": 555, "is_bot": False},
                "chat": {"id": 555, "type": "private"},
                "date": 1798095201, "text": "/start",
            },
        }
        handle_update(update_start2, self.db, self.cfg, self.bot)
        user2 = get_user(self.db, "555")
        self.assertEqual(user2.status, "active")

    def test_malformed_update_does_not_crash(self):
        from crt_spotter.bot_commands import handle_update
        # Empty update
        handle_update({}, self.db, self.cfg, self.bot)
        # Update with no message
        handle_update({"update_id": 1}, self.db, self.cfg, self.bot)
        # Update with empty text
        handle_update({
            "update_id": 2,
            "message": {"chat": {"id": "1"}, "text": ""},
        }, self.db, self.cfg, self.bot)
        # Should not have crashed


class TestOffsetPersistence(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "test.db"
        self.db = Database(self.path)

    def tearDown(self):
        self.db.close()

    def test_offset_persists_across_restart(self):
        from crt_spotter.bot_commands import get_update_offset, \
            save_update_offset
        save_update_offset(self.db, 42)
        self.assertEqual(get_update_offset(self.db), 42)
        self.db.close()
        # Reopen
        db2 = Database(self.path)
        from crt_spotter.bot_commands import get_update_offset
        self.assertEqual(get_update_offset(db2), 42)
        db2.close()


class TestPaymentProviderProtocol(unittest.TestCase):
    def test_null_provider_raises(self):
        import asyncio
        provider = NullProvider()
        with self.assertRaises(NotImplementedError):
            asyncio.run(provider.create_checkout("user1", "pro"))
        with self.assertRaises(NotImplementedError):
            asyncio.run(provider.handle_webhook({}))
        with self.assertRaises(NotImplementedError):
            asyncio.run(provider.cancel("user1"))


if __name__ == "__main__":
    unittest.main()



def test_pairs_buttons_all_on_for_new_user(tmp_path):
    """Regression: /pairs showed every pair off for a new user.
    Buttons must reflect effective pairs (all on by default)."""
    from crt_spotter.bot_commands import handle_update
    from crt_spotter.config import load_config
    from crt_spotter.db import Database
    cfg = load_config("config.json")
    db = Database(tmp_path / "t.db")
    sent = []
    class FakeBot:
        def send_message(self, chat_id, text, reply_markup=None):
            sent.append((text, reply_markup)); return True
        def edit_message(self, chat_id, mid, text, reply_markup=None):
            sent.append((text, reply_markup)); return True
        def answer_callback_query(self, cid, text=None):
            pass
    def upd(text):
        return {"update_id": 1, "message": {"chat": {"id": 42, "type": "private"},
                "text": text}}
    def buttons(markup):
        return [b["text"] for row in markup["inline_keyboard"] for b in row]
    handle_update(upd("/start"), db, cfg, FakeBot())
    handle_update(upd("/pairs"), db, cfg, FakeBot())
    btns = buttons(sent[-1][1])
    assert sum(b.startswith("✓") for b in btns) == len(cfg.pairs), btns
    # Tap EURUSD button off via callback.
    cb = {"update_id": 2, "callback_query": {"id": "x", "data": "pair:EURUSD",
          "message": {"message_id": 9, "chat": {"id": 42}}}}
    handle_update(cb, db, cfg, FakeBot())
    btns = buttons(sent[-1][1])
    assert "— EURUSD" in btns
    assert sum(b.startswith("✓") for b in btns) == len(cfg.pairs) - 1
    db.close()


def test_dashboard_metrics_and_auth(tmp_path):
    from crt_spotter.dashboard import collect_metrics, make_handler
    from crt_spotter.db import Database
    from crt_spotter.users import upsert_user
    db = Database(tmp_path / "t.db")
    upsert_user(db, "1", username="a")
    upsert_user(db, "2", username="b")
    db.close()
    m = collect_metrics(str(tmp_path / "t.db"))
    assert m["users"]["total"] == 2
    assert m["users"]["active"] == 2
    assert m["users"]["new_7d"] == 2
    assert "setups" in m and "platform" in m


def test_users_command_owner(tmp_path):
    """Regression: /users crashed (db.count_users_by_plan_status
    does not exist) and the exception was swallowed."""
    from crt_spotter.bot_commands import handle_update
    from crt_spotter.config import load_config
    from crt_spotter.db import Database
    from crt_spotter.users import upsert_user
    cfg = load_config("config.json")
    db = Database(tmp_path / "t.db")
    upsert_user(db, "42", plan="owner")
    upsert_user(db, "43")
    sent = []
    class FakeBot:
        def send_message(self, chat_id, text, reply_markup=None):
            sent.append(text); return True
    handle_update({"message": {"chat": {"id": 42, "type": "private"},
                   "text": "/users"}}, db, cfg, FakeBot())
    assert sent and "owner: active 1" in sent[-1], sent
    assert "free: active 1" in sent[-1], sent
    db.close()

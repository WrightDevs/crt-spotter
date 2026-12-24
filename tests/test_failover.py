"""Tests for provider failover, circuit breaker, and fallback labelling.

Uses mock providers, fake clock, no real sleeping or network.
"""
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import MagicMock, patch

from crt_spotter.alerts import (format_fallback_notice, format_recovery_notice,
                                format_setup_alert)
from crt_spotter.config import Config
from crt_spotter.db import Database
from crt_spotter.models import Bar, Candle, HeadsUp, Setup
from crt_spotter.providers import Provider, ProviderError
from crt_spotter.scanner import (_provider_cooldown_seconds,
                                 _fetch_symbol_with_fallback,
                                 _is_invalidated, _bars_usable)
from tests.helpers import cfg, candle

UTC = timezone.utc


class MockProvider(Provider):
    """Mock provider that can be configured to succeed or fail."""

    def __init__(self, name, cfg, bars=None, error=None, api_calls=1,
                 source_symbol_suffix=""):
        super().__init__(cfg)
        self.name = name
        self.bars = bars or []
        self.error = error
        self.api_calls = api_calls
        self.source_symbol_suffix = source_symbol_suffix
        self.call_count = 0
        self.last_call_args = None

    def fetch_bars(self, symbol, start, end):
        self.call_count += 1
        self.last_call_args = (symbol, start, end)
        if self.error:
            raise ProviderError(f"{self.name}: {self.error}")
        return type("FetchResult", (), {
            "bars": self.bars,
            "source": self.name,
            "source_symbol": symbol + self.source_symbol_suffix,
            "price_basis": "mock",
            "api_calls": self.api_calls,
        })()


def make_bars(symbol, count=5, start=None, interval=15):
    """Create a list of mock Bar objects."""
    if start is None:
        start = datetime(2026, 12, 20, 22, 0, tzinfo=UTC)
    bars = []
    for i in range(count):
        t = start + timedelta(minutes=interval * i)
        bars.append(Bar(
            symbol=symbol, open_time=t,
            open=1.1 + i * 0.0001, high=1.1 + i * 0.0001 + 0.0002,
            low=1.1 + i * 0.0001 - 0.0001, close=1.1 + i * 0.0001 + 0.0001,
            spread=0.0001, source_symbol=symbol + "/USD",
            interval_minutes=interval))
    return bars


def make_cfg(**overrides):
    c = Config()
    c.tick_size = {"EURUSD": 0.00001, "XAUUSD": 0.01}
    c.assumed_spread = {"EURUSD": 0.00010, "XAUUSD": 0.35}
    c.api_sleep_enabled = False  # no real sleeping in tests
    c.api_pace_seconds = 0.0
    c.api_batch_size = 6
    c.api_batch_pause_seconds = 0.0
    c.max_api_credits_per_day = 750
    c.incremental_window_days = 3
    c.lookback_days = 400
    c.stale_minutes = 45
    c.heads_up_enabled = False
    c.chart_enabled = False
    c.provider_chain = ["twelvedata", "yahoo"]
    for k, v in overrides.items():
        setattr(c, k, v)
    return c


class TestCooldownCalculation(unittest.TestCase):
    def test_rate_limit_cooldown_70s(self):
        cfg = make_cfg()
        cooldown = _provider_cooldown_seconds("rate-limited", 1, cfg)
        self.assertEqual(cooldown, 70)

    def test_429_cooldown_70s(self):
        cfg = make_cfg()
        cooldown = _provider_cooldown_seconds("HTTP 429", 1, cfg)
        self.assertEqual(cooldown, 70)

    def test_other_error_10min(self):
        cfg = make_cfg()
        cooldown = _provider_cooldown_seconds("timeout", 1, cfg)
        self.assertEqual(cooldown, 600)

    def test_exponential_backoff_cap_1hour(self):
        cfg = make_cfg()
        # failure_count 5: 600 * 2^4 = 9600, capped at 3600
        cooldown = _provider_cooldown_seconds("timeout", 5, cfg)
        self.assertEqual(cooldown, 3600)


class TestFallbackLabels(unittest.TestCase):
    def test_fallback_notice_format(self):
        msg = format_fallback_notice("twelvedata", "yahoo", "rate limit")
        self.assertIn("twelvedata unavailable", msg)
        self.assertIn("yahoo fallback", msg)
        self.assertIn("Spotter only", msg)

    def test_recovery_notice_format(self):
        msg = format_recovery_notice("twelvedata")
        self.assertIn("twelvedata back online", msg)
        self.assertIn("Spotter only", msg)

    def test_setup_alert_fallback_label(self):
        c1 = candle(0, 1.1050, 1.1100, 1.1000, 1.1060)
        c2 = candle(1, 1.1040, 1.1090, 1.0985, 1.1070)
        setup = Setup(
            symbol="EURUSD", timeframe="daily", direction="bullish",
            c1_open=c1.open_time, c1_close=c1.close_time,
            crh=c1.high, crl=c1.low, eq=c1.eq,
            c2_open=c2.open_time, c2_close_time=c2.close_time,
            c2_close=c2.close, sweep_extreme=c2.low,
            sweep_depth=0.0015, sweep_depth_pct=15.0,
            c3_open=c2.close_time, c3_close_time=None,
            source="yahoo", source_symbol="EURUSD/USD",
        )
        text = format_setup_alert(setup, is_fallback=True)
        self.assertIn("— fallback", text)
        self.assertIn("Spotter only", text)


class TestFailoverSelection(unittest.TestCase):
    def setUp(self):
        self.dir = mkdtemp()
        self.path = Path(self.dir) / "test.db"
        self.db = Database(self.path)

    def tearDown(self):
        self.db.close()

    def test_primary_rate_limit_uses_fallback(self):
        cfg = make_cfg()
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
        symbol = "EURUSD"

        primary = MockProvider("twelvedata", cfg, error="rate-limited: 429")
        # Fallback bars must be fresh (not stale)
        fb_start = now - timedelta(minutes=75)
        fallback = MockProvider("yahoo", cfg, bars=make_bars(symbol, start=fb_start))

        with patch("crt_spotter.scanner.get_provider",
                   lambda name, c: primary if name == "twelvedata" else fallback):
            last_call = [0.0]
            result = _fetch_symbol_with_fallback(
                symbol, cfg, self.db, now, last_call)

        self.assertIsNotNone(result)
        bars, source, source_symbol, provider_used, is_fallback = result
        self.assertEqual(provider_used, "yahoo")
        self.assertTrue(is_fallback)
        self.assertEqual(source, "yahoo")
        self.assertGreater(len(bars), 0)

    def test_primary_stale_fallback_fresh(self):
        """Primary returns bars with stale last bar → use fallback."""
        cfg = make_cfg()
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
        symbol = "EURUSD"

        # Primary bars end 3 hours ago (stale)
        stale_start = now - timedelta(hours=3)
        primary_bars = make_bars(symbol, count=5, start=stale_start)
        primary = MockProvider("twelvedata", cfg, bars=primary_bars)
        # Fallback bars are fresh (ending near now)
        fallback_start = now - timedelta(minutes=75)
        fallback_bars = make_bars(symbol, count=5, start=fallback_start)
        fallback = MockProvider("yahoo", cfg, bars=fallback_bars)

        with patch("crt_spotter.scanner.get_provider",
                   lambda name, c: primary if name == "twelvedata" else fallback):
            last_call = [0.0]
            result = _fetch_symbol_with_fallback(
                symbol, cfg, self.db, now, last_call)

        self.assertIsNotNone(result)
        bars, source, source_symbol, provider_used, is_fallback = result
        self.assertEqual(provider_used, "yahoo")
        self.assertTrue(is_fallback)

    def test_all_providers_fail_returns_none(self):
        cfg = make_cfg()
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
        symbol = "EURUSD"

        primary = MockProvider("twelvedata", cfg, error="rate-limited: 429")
        fallback = MockProvider("yahoo", cfg, error="outage")

        with patch("crt_spotter.scanner.get_provider",
                   lambda name, c: primary if name == "twelvedata" else fallback):
            last_call = [0.0]
            result = _fetch_symbol_with_fallback(
                symbol, cfg, self.db, now, last_call)

        self.assertIsNone(result)
        self.assertEqual(primary.call_count, 1)
        self.assertEqual(fallback.call_count, 1)


class TestCircuitBreaker(unittest.TestCase):
    def setUp(self):
        self.dir = mkdtemp()
        self.path = Path(self.dir) / "test.db"
        self.db = Database(self.path)

    def tearDown(self):
        self.db.close()

    def test_circuit_open_blocks_primary(self):
        cfg = make_cfg()
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)

        # Open the circuit for twelvedata
        self.db.record_failure("twelvedata", "rate-limited: 429",
                               _provider_cooldown_seconds("429", 1, cfg),
                               now)

        # Circuit should be open
        self.assertTrue(self.db.is_circuit_open("twelvedata", now))

        symbol = "EURUSD"
        primary = MockProvider("twelvedata", cfg, error="should not be called")
        fb_start = now - timedelta(minutes=75)
        fallback = MockProvider("yahoo", cfg, bars=make_bars(symbol, start=fb_start))

        with patch("crt_spotter.scanner.get_provider",
                   lambda name, c: primary if name == "twelvedata" else fallback):
            last_call = [0.0]
            result = _fetch_symbol_with_fallback(
                symbol, cfg, self.db, now, last_call)

        self.assertIsNotNone(result)
        bars, source, source_symbol, provider_used, is_fallback = result
        self.assertEqual(provider_used, "yahoo")
        self.assertTrue(is_fallback)
        # Primary should NOT have been called
        self.assertEqual(primary.call_count, 0)

    def test_circuit_half_open_after_cooldown(self):
        cfg = make_cfg()
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)

        # Open circuit with short cooldown
        self.db.record_failure("twelvedata", "timeout",
                               _provider_cooldown_seconds("timeout", 1, cfg),
                               now)

        # Advance time past cooldown (600s = 10 min)
        later = now + timedelta(seconds=601)
        # Circuit should now be half_open (not blocking)
        self.assertFalse(self.db.is_circuit_open("twelvedata", later))

    def test_repeated_failures_double_cooldown(self):
        cfg = make_cfg()
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)

        # First failure
        self.db.record_failure("twelvedata", "timeout",
                               _provider_cooldown_seconds("timeout", 1, cfg),
                               now)
        c1 = self.db.get_circuit("twelvedata")
        self.assertEqual(c1["failure_count"], 1)

        # Second failure: pass base cooldown, record_failure doubles it
        self.db.record_failure("twelvedata", "timeout",
                               _provider_cooldown_seconds("timeout", 1, cfg),
                               now)
        c2 = self.db.get_circuit("twelvedata")
        self.assertEqual(c2["failure_count"], 2)
        # Cooldown should be doubled: 600 * 2 = 1200
        cooldown_until = datetime.fromisoformat(c2["cooldown_until"])
        expected = now + timedelta(seconds=1200)
        self.assertAlmostEqual(cooldown_until.timestamp(),
                               expected.timestamp(), delta=5)


class TestCircuitSurvivesRestart(unittest.TestCase):
    def test_circuit_persists_across_db_reopen(self):
        cfg = make_cfg()
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)

        dir1 = mkdtemp()
        path1 = Path(dir1) / "test.db"
        db1 = Database(path1)
        db1.record_failure("twelvedata", "rate-limited: 429",
                           _provider_cooldown_seconds("429", 1, cfg),
                           now)
        db1.close()

        # Reopen database (simulate restart)
        db2 = Database(path1)
        self.assertTrue(db2.is_circuit_open("twelvedata", now))
        db2.close()


class TestDedupAcrossProviders(unittest.TestCase):
    def test_same_setup_primary_then_fallback_one_alert(self):
        """Setup dedup key is based on candle open times, not prices."""
        dir1 = mkdtemp()
        path1 = Path(dir1) / "test.db"
        db = Database(path1)

        key1 = "setup:EURUSD:daily:bullish:2026-01-05T22:00:00+00:00:2026-01-06T22:00:00+00:00"
        key2 = "setup:EURUSD:daily:bullish:2026-01-05T22:00:00+00:00:2026-01-06T22:00:00+00:00"

        # Same key → dedup works even if prices differ between providers
        self.assertTrue(db.enqueue_alert(key1, "setup", "alert from primary"))
        self.assertFalse(db.enqueue_alert(key2, "setup", "alert from fallback"))
        db.close()


class TestBarsUsable(unittest.TestCase):
    def test_bars_usable_when_fresh(self):
        cfg = make_cfg()
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
        bars = make_bars("EURUSD", count=5,
                         start=now - timedelta(minutes=30))
        self.assertTrue(_bars_usable(bars, "EURUSD", cfg, now))

    def test_bars_not_usable_when_stale(self):
        cfg = make_cfg()
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
        # Last bar 2 hours ago, market open → stale
        bars = make_bars("EURUSD", count=5,
                         start=now - timedelta(hours=3))
        self.assertFalse(_bars_usable(bars, "EURUSD", cfg, now))

    def test_empty_bars_not_usable(self):
        cfg = make_cfg()
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
        self.assertFalse(_bars_usable([], "EURUSD", cfg, now))


if __name__ == "__main__":
    unittest.main()

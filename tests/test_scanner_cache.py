"""Tests for bar caching, credit budget, pacing, and rate-limit handling."""
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import mkdtemp

from crt_spotter.config import Config
from crt_spotter.db import Database
from crt_spotter.models import Bar, Setup
from crt_spotter.scanner import _pace, _fetch_symbol_bars, _is_invalidated
from tests.helpers import cfg, bar as make_bar, candle

UTC = timezone.utc


class TestBarCache(unittest.TestCase):
    def setUp(self):
        self.dir = mkdtemp()
        self.path = Path(self.dir) / "test.db"
        self.db = Database(self.path)

    def tearDown(self):
        self.db.close()

    def test_save_and_get_cached_bars(self):
        symbol = "EURUSD"
        start = datetime(2026, 12, 1, 22, 0, tzinfo=UTC)
        bars = [
            Bar(symbol, start + timedelta(minutes=15 * i),
                1.1 + i * 0.0001, 1.1 + i * 0.0001 + 0.0002,
                1.1 + i * 0.0001 - 0.0001, 1.1 + i * 0.0001 + 0.0001,
                spread=0.0001, source_symbol="EUR/USD", interval_minutes=15)
            for i in range(10)
        ]
        written = self.db.save_bars(symbol, bars)
        self.assertEqual(written, 10)

        fetched = self.db.get_cached_bars(symbol, start, start + timedelta(days=1))
        self.assertEqual(len(fetched), 10)
        self.assertEqual(fetched[0].open, 1.1)
        self.assertEqual(fetched[-1].close, 1.1 + 9 * 0.0001 + 0.0001)

    def test_get_cached_extent(self):
        symbol = "GBPUSD"
        self.assertIsNone(self.db.get_cached_extent(symbol)[0])

        start = datetime(2026, 12, 1, 22, 0, tzinfo=UTC)
        bars = [
            Bar(symbol, start + timedelta(minutes=15 * i),
                1.2, 1.21, 1.19, 1.205,
                spread=0.0002, source_symbol="GBP/USD")
            for i in range(5)
        ]
        self.db.save_bars(symbol, bars)
        mn, mx = self.db.get_cached_extent(symbol)
        self.assertIsNotNone(mn)
        self.assertIsNotNone(mx)
        self.assertEqual(mn, start)
        self.assertEqual(mx, start + timedelta(minutes=15 * 4))

    def test_prune_bars(self):
        symbol = "USDJPY"
        old = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
        new = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
        bars = [
            Bar(symbol, old + timedelta(hours=i), 1.0, 1.01, 0.99, 1.0,
                source_symbol="USD/JPY")
            for i in range(3)
        ] + [
            Bar(symbol, new + timedelta(hours=i), 1.0, 1.01, 0.99, 1.0,
                source_symbol="USD/JPY")
            for i in range(3)
        ]
        self.db.save_bars(symbol, bars)
        deleted = self.db.prune_bars(keep_days=30, buffer_days=0)
        self.assertEqual(deleted, 3)  # 3 old bars deleted

    def test_upsert_does_not_duplicate(self):
        """INSERT OR IGNORE: first write wins, fallback doesn't overwrite primary."""
        symbol = "AUDUSD"
        t = datetime(2026, 12, 1, 22, 0, tzinfo=UTC)
        b_primary = Bar(symbol, t, 1.1, 1.11, 1.09, 1.10,
                        source_symbol="EUR/USD")  # primary data
        b_fallback = Bar(symbol, t, 1.15, 1.16, 1.14, 1.15,
                         source_symbol="AUD/USD")  # fallback data
        self.db.save_bars(symbol, [b_primary])
        self.db.save_bars(symbol, [b_fallback])  # ignored: primary already exists
        fetched = self.db.get_cached_bars(symbol, t, t + timedelta(days=1))
        self.assertEqual(len(fetched), 1)
        self.assertEqual(fetched[0].open, 1.1)  # primary preserved


class TestCreditTracking(unittest.TestCase):
    def setUp(self):
        self.dir = mkdtemp()
        self.path = Path(self.dir) / "test.db"
        self.db = Database(self.path)

    def tearDown(self):
        self.db.close()

    def test_record_and_get_credits(self):
        today = "2026-12-24"
        self.assertEqual(self.db.get_api_credits(today), 0)
        self.db.record_api_credits(today, 5)
        self.assertEqual(self.db.get_api_credits(today), 5)
        self.db.record_api_credits(today, 3)
        self.assertEqual(self.db.get_api_credits(today), 8)


class TestPacing(unittest.TestCase):
    def test_pace_no_sleep_when_disabled(self):
        cfg = Config()
        cfg.api_sleep_enabled = False
        last = [0.0]
        # Should not raise and should not sleep
        _pace(last, cfg)

    def test_pace_with_sleep(self):
        cfg = Config()
        cfg.api_sleep_enabled = True
        cfg.api_pace_seconds = 0.01  # very short for test
        last = [0.0]
        _pace(last, cfg)
        self.assertGreater(last[0], 0.0)


class TestInvalidation(unittest.TestCase):
    """Re-test invalidation through scanner's _is_invalidated."""

    def test_bearish_invalidated(self):
        c1 = candle(0, 0.83508, 0.83801, 0.83215, 0.83700, symbol="EURGBP")
        c2 = candle(1, 0.83700, 0.84135, 0.83200, 0.83524, symbol="EURGBP")
        c3 = candle(2, 0.83524, 0.83880, 0.83300, 0.83700, symbol="EURGBP")

        cfg_obj = cfg()
        setup = Setup(
            symbol="EURGBP", timeframe="weekly", direction="bearish",
            c1_open=c1.open_time, c1_close=c1.close_time,
            crh=c1.high, crl=c1.low, eq=c1.eq,
            c2_open=c2.open_time, c2_close_time=c2.close_time,
            c2_close=c2.close,
            sweep_extreme=c2.high,
            sweep_depth=0.00334, sweep_depth_pct=55.7,
            c3_open=c3.open_time, c3_close_time=None,
        )
        invalidated, extreme = _is_invalidated(setup, [c3], cfg_obj)
        self.assertTrue(invalidated)
        self.assertEqual(extreme, c3.high)

    def test_touch_within_threshold_not_invalidated(self):
        c1 = candle(0, 1.1050, 1.1100, 1.1000, 1.1060)
        c2 = candle(1, 1.1060, 1.1118, 1.1010, 1.1030)
        c3 = candle(2, 1.1030, 1.11005, 1.1015, 1.1040)

        cfg_obj = cfg()
        setup = Setup(
            symbol="EURUSD", timeframe="daily", direction="bearish",
            c1_open=c1.open_time, c1_close=c1.close_time,
            crh=c1.high, crl=c1.low, eq=c1.eq,
            c2_open=c2.open_time, c2_close_time=c2.close_time,
            c2_close=c2.close,
            sweep_extreme=c2.high,
            sweep_depth=0.0018, sweep_depth_pct=18.0,
            c3_open=c3.open_time, c3_close_time=None,
        )
        invalidated, extreme = _is_invalidated(setup, [c3], cfg_obj)
        self.assertFalse(invalidated)


if __name__ == "__main__":
    unittest.main()

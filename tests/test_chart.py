import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from crt_spotter.alerts import (TelegramSender, caption_heads_up,
                                caption_setup, flush_outbox, format_setup_alert)
from crt_spotter.chart import render_chart
from crt_spotter.config import Config
from crt_spotter.db import Database
from crt_spotter.engine import scan_candles
from crt_spotter.models import HeadsUp
from tests.helpers import candle, cfg

import tempfile
from pathlib import Path

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
UTC = timezone.utc


def make_cfg():
    c = Config()
    c.tick_size = {"EURUSD": 0.00001, "XAUUSD": 0.01}
    c.assumed_spread = {"EURUSD": 0.00010, "XAUUSD": 0.35}
    return c


def bullish_setup_candles():
    """C1: 1.1000-1.1100, C2 sweeps low, closes inside -> bullish setup."""
    return [
        candle(0, 1.1050, 1.1100, 1.1000, 1.1060),   # C1
        candle(1, 1.1040, 1.1090, 1.0985, 1.1070),   # C2 (setup)
        candle(2, 1.1070, 1.1080, 1.1020, 1.1050),   # C3 (forming, inside)
    ]


def bearish_setup_candles():
    """C1: 1.1000-1.1100, C2 sweeps high, closes inside -> bearish setup."""
    return [
        candle(0, 1.1050, 1.1100, 1.1000, 1.1060),   # C1
        candle(1, 1.1060, 1.1118, 1.1010, 1.1030),   # C2 (setup)
        candle(2, 1.1030, 1.1050, 1.0985, 1.1040),   # C3 (forming, inside)
    ]


class TestChartRenderer(unittest.TestCase):
    def test_bullish_setup_png(self):
        candles = bullish_setup_candles()
        setups = scan_candles(candles, make_cfg())
        self.assertEqual(len(setups), 1)
        s = setups[0]
        png = render_chart(candles, s, make_cfg())
        self.assertTrue(png.startswith(PNG_MAGIC))
        self.assertGreater(len(png), 1000)

    def test_bearish_setup_png(self):
        candles = bearish_setup_candles()
        setups = scan_candles(candles, make_cfg())
        self.assertEqual(len(setups), 2)  # C3 chains against C2
        s = setups[0]  # first setup (bearish)
        png = render_chart(candles, s, make_cfg())
        self.assertTrue(png.startswith(PNG_MAGIC))
        self.assertGreater(len(png), 1000)

    def test_heads_up_with_forming_candle(self):
        candles = bullish_setup_candles()
        setups = scan_candles(candles, make_cfg())
        s = setups[0]
        # Forming C3 sweeps C2's high -> bearish heads-up against C2
        c2 = candles[1]
        forming = candle(3, 1.1070, 1.1125, 1.1060, 1.1080)
        hu = HeadsUp(
            symbol="EURUSD", timeframe="daily", direction="bearish",
            c1_open=c2.open_time, crh=c2.high, crl=c2.low, eq=c2.eq,
            sweep_extreme=1.1125)
        png = render_chart(candles, hu, make_cfg(), forming=forming)
        self.assertTrue(png.startswith(PNG_MAGIC))

    def test_chained_setup_c1_was_previous_c2(self):
        """Chained CRT: C1 of second setup = C2 of first setup."""
        candles = [
            candle(0, 1.1050, 1.1100, 1.1000, 1.1060),   # original C1
            candle(1, 1.1040, 1.1090, 1.0985, 1.1070),   # original C2 (setup 1)
            candle(2, 1.1070, 1.1118, 1.1010, 1.1030),   # C3 sweeps C2 high -> setup 2
        ]
        setups = scan_candles(candles, make_cfg())
        self.assertEqual(len(setups), 2)
        # Second setup: C1 is the first setup's C2
        s2 = setups[1]
        self.assertEqual(s2.c1_open, setups[0].c2_open)
        png = render_chart(candles, s2, make_cfg())
        self.assertTrue(png.startswith(PNG_MAGIC))

    def test_xauusd_weekly_chart(self):
        """Gold weekly setup with 2dp price formatting."""
        candles = [
            candle(0, 3747.53, 3852.46, 3642.59, 3747.53,
                   symbol="XAUUSD"),
            candle(1, 3747.53, 3800.00, 3613.89, 3655.56,
                   symbol="XAUUSD"),
        ]
        setups = scan_candles(candles, make_cfg())
        if setups:
            s = setups[0]
            png = render_chart(candles, s, make_cfg())
            self.assertTrue(png.startswith(PNG_MAGIC))


class TestCaptionLength(unittest.TestCase):
    def test_setup_caption_under_1024(self):
        candles = bullish_setup_candles()
        setups = scan_candles(candles, make_cfg())
        s = setups[0]
        cap = caption_setup(s)
        self.assertLess(len(cap), 1024)

    def test_heads_up_caption_under_1024(self):
        candles = bullish_setup_candles()
        setups = scan_candles(candles, make_cfg())
        c2 = candles[1]
        hu = HeadsUp(
            symbol="EURUSD", timeframe="daily", direction="bullish",
            c1_open=c2.open_time, crh=c2.high, crl=c2.low, eq=c2.eq,
            sweep_extreme=1.0985)
        cap = caption_heads_up(hu)
        self.assertLess(len(cap), 1024)


class TestChartOutboxDedup(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "test.db"

    def test_flush_twice_dry_run_consumes_nothing(self):
        db = Database(self.path)
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
        db.enqueue_alert("setup:chart1", "setup", "Test alert message",
                         chart_blob=png)

        sender = TelegramSender(dry_run=True)

        # First flush: dry-run, consumes nothing
        r1 = flush_outbox(db, sender)
        self.assertEqual(r1["dry_run"], 1)
        self.assertEqual(len(db.pending_alerts()), 1)

        # Second flush: still dry-run, still nothing consumed
        r2 = flush_outbox(db, sender)
        self.assertEqual(r2["dry_run"], 1)
        self.assertEqual(len(db.pending_alerts()), 1)
        db.close()


class TestChartFallback(unittest.TestCase):
    def test_render_setup_chart_returns_none_on_failure(self):
        """Chart renderer failure returns None — alert path continues."""
        from crt_spotter.scanner import _render_setup_chart
        candles = bullish_setup_candles()
        setups = scan_candles(candles, make_cfg())
        s = setups[0]

        # Empty candle list — renderer can't find C1/C2, should not crash
        result = _render_setup_chart(s, [], make_cfg(), datetime.now(UTC))
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()

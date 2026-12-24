import tempfile
import unittest
from pathlib import Path

from crt_spotter.alerts import (TelegramSender, flush_outbox, format_invalidation,
                                format_setup_alert)
from crt_spotter.db import Database
from crt_spotter.engine import scan_candles
from crt_spotter.models import HeadsUp
from tests.helpers import candle, cfg


def make_setup():
    candles = [candle(0, 1.1050, 1.1100, 1.1000, 1.1060),
               candle(1, 1.1040, 1.1090, 1.0985, 1.1070)]
    return scan_candles(candles, cfg())[0]


class TestDedup(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "test.db"

    def test_duplicate_alert_prevented_across_restart(self):
        db = Database(self.path)
        self.assertTrue(db.enqueue_alert("setup:x", "setup", "hello"))
        self.assertFalse(db.enqueue_alert("setup:x", "setup", "hello"))
        db.mark_sent("setup:x")
        db.close()
        # Simulate restart: reopen the same database file.
        db2 = Database(self.path)
        self.assertFalse(db2.enqueue_alert("setup:x", "setup", "hello"))
        self.assertEqual(db2.pending_alerts(), [])
        db2.close()

    def test_heads_up_once_only(self):
        hu = HeadsUp(symbol="EURUSD", timeframe="daily",
                     direction="bullish",
                     c1_open=candle(0, 1, 1, 1, 1).open_time,
                     crh=1.11, crl=1.10, eq=1.105, sweep_extreme=1.0985)
        db = Database(self.path)
        self.assertTrue(db.enqueue_alert(hu.dedup_key, "heads_up", "hu"))
        self.assertFalse(db.enqueue_alert(hu.dedup_key, "heads_up", "hu"))
        db.close()
        db2 = Database(self.path)
        self.assertFalse(db2.enqueue_alert(hu.dedup_key, "heads_up", "hu"))
        db2.close()

    def test_dry_run_does_not_consume_alert(self):
        db = Database(self.path)
        db.enqueue_alert("setup:y", "setup", "msg")
        sender = TelegramSender(dry_run=True)
        result = flush_outbox(db, sender)
        self.assertEqual(result["sent"], 0)
        self.assertEqual(result["dry_run"], 1)
        self.assertEqual(len(db.pending_alerts()), 1)  # still pending
        db.close()

    def test_setup_saved_with_blank_taken_reason(self):
        db = Database(self.path)
        s = make_setup()
        self.assertTrue(db.save_setup(s))
        self.assertFalse(db.save_setup(s))  # duplicate ignored
        rows = db.list_setups()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["taken"], "")
        self.assertEqual(rows[0]["reason"], "")
        db.close()

    def test_alert_format_contains_required_fields(self):
        s = make_setup()
        s.tags = {"prior_level": "no", "htf_fvg": "no",
                  "weekly_agreement": "agrees with last weekly setup",
                  "sweep_session": "London"}
        s.data_status = "live"
        s.source = "yahoo"
        text = format_setup_alert(s)
        for needle in ("EURUSD", "Daily", "bullish", "CRH", "CRL", "EQ",
                       "below the range low", "closed back inside",
                       "Now (C3)", "London", "Data: live", "Spotter only"):
            self.assertIn(needle, text)

    def test_invalidation_alert_format(self):
        s = make_setup()
        s.direction = "bearish"
        s.crh = 1.1100
        s.crl = 1.1000
        text = format_invalidation(s, 1.1115)
        self.assertIn("INVALIDATED", text)
        self.assertIn("EURUSD", text)
        self.assertIn("Daily", text)
        self.assertIn("bearish", text)
        self.assertIn("1.11150", text)
        self.assertIn("Spotter only", text)

    def test_invalidation_dedup_across_restart(self):
        db = Database(self.path)
        key = "invalidation:EURUSD:daily:bearish:2026-01-05T22:00:00+00:00:2026-01-06T22:00:00+00:00"
        self.assertTrue(db.enqueue_alert(key, "invalidation", "invalidated msg"))
        self.assertFalse(db.enqueue_alert(key, "invalidation", "invalidated msg"))
        db.mark_sent(key)
        db.close()
        # Simulate restart
        db2 = Database(self.path)
        self.assertFalse(db2.enqueue_alert(key, "invalidation", "invalidated msg"))
        db2.close()


if __name__ == "__main__":
    unittest.main()

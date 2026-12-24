import unittest
from datetime import datetime, timezone

from crt_spotter.aggregate import aggregate
from crt_spotter.timeutil import daily_bucket, market_open, weekly_bucket
from tests.helpers import bar

UTC = timezone.utc


class TestAnchoring(unittest.TestCase):
    def test_sunday_1700_ny_opens_monday_candle(self):
        # Sunday 2026-12-20 18:00 NY = 23:00 UTC (EST, UTC-5)
        t = datetime(2026, 12, 20, 23, 0, tzinfo=UTC)
        open_utc, close_utc = daily_bucket(t)
        self.assertEqual(open_utc, datetime(2026, 12, 20, 22, 0, tzinfo=UTC))
        self.assertEqual(close_utc, datetime(2026, 12, 21, 22, 0, tzinfo=UTC))

    def test_weekend_gap_is_none(self):
        # Saturday 2026-12-19 12:00 NY; Friday 18:00 NY; Sunday 12:00 NY
        for t in (datetime(2026, 12, 19, 17, tzinfo=UTC),
                  datetime(2026, 12, 18, 23, tzinfo=UTC),
                  datetime(2026, 12, 20, 17, tzinfo=UTC)):
            self.assertIsNone(daily_bucket(t), t)
            self.assertFalse(market_open(t), t)

    def test_dst_spring_forward_day_boundary(self):
        # DST starts Sun 2026-03-08 in NY. Monday candle opens Sun 17:00
        # EDT = 21:00 UTC (not 22:00).
        t = datetime(2026, 3, 8, 23, 0, tzinfo=UTC)  # Sun 19:00 EDT
        open_utc, close_utc = daily_bucket(t)
        self.assertEqual(open_utc, datetime(2026, 3, 8, 21, 0, tzinfo=UTC))
        self.assertEqual(close_utc, datetime(2026, 3, 9, 21, 0, tzinfo=UTC))
        # The Friday before still closed 17:00 EST = 22:00 UTC.
        fri = datetime(2026, 3, 6, 20, 0, tzinfo=UTC)  # Fri 15:00 EST
        self.assertEqual(daily_bucket(fri)[1],
                         datetime(2026, 3, 6, 22, 0, tzinfo=UTC))

    def test_dst_fall_back_day_boundary(self):
        # DST ends Sun 2026-11-01. Monday candle opens Sun 17:00 EST
        # = 22:00 UTC; previous Friday closed 17:00 EDT = 21:00 UTC.
        t = datetime(2026, 11, 1, 23, 0, tzinfo=UTC)  # Sun 18:00 EST
        open_utc, close_utc = daily_bucket(t)
        self.assertEqual(open_utc, datetime(2026, 11, 1, 22, 0, tzinfo=UTC))
        self.assertEqual(close_utc, datetime(2026, 11, 2, 22, 0, tzinfo=UTC))
        fri = datetime(2026, 10, 30, 19, 0, tzinfo=UTC)  # Fri 15:00 EDT
        self.assertEqual(daily_bucket(fri)[1],
                         datetime(2026, 10, 30, 21, 0, tzinfo=UTC))

    def test_weekly_bucket_sunday_to_friday(self):
        # Wednesday 2026-12-23 12:00 NY
        t = datetime(2026, 12, 23, 17, 0, tzinfo=UTC)
        open_utc, close_utc = weekly_bucket(t)
        self.assertEqual(open_utc, datetime(2026, 12, 20, 22, 0, tzinfo=UTC))
        self.assertEqual(close_utc, datetime(2026, 12, 25, 22, 0, tzinfo=UTC))

    def test_friday_candle_closes_friday_1700(self):
        t = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)  # Fri 15:00 NY
        open_utc, close_utc = daily_bucket(t)
        self.assertEqual(open_utc, datetime(2026, 12, 17, 22, 0, tzinfo=UTC))
        self.assertEqual(close_utc, datetime(2026, 12, 18, 22, 0, tzinfo=UTC))

    def test_aggregate_skips_weekend_bars(self):
        bars = [
            bar(datetime(2026, 12, 18, 21, 45, tzinfo=UTC), 1.0, 1.1, 0.9, 1.05),
            bar(datetime(2026, 12, 19, 12, 0, tzinfo=UTC), 9.0, 9.9, 9.0, 9.5),
            bar(datetime(2026, 12, 20, 22, 0, tzinfo=UTC), 1.05, 1.2, 1.0, 1.15),
        ]
        candles = aggregate(bars, "daily")
        self.assertEqual(len(candles), 2)
        self.assertEqual(candles[0].high, 1.1)
        self.assertEqual(candles[1].open, 1.05)


from crt_spotter.aggregate import aggregate
from crt_spotter.timeutil import daily_bucket, market_open, weekly_bucket
from tests.helpers import bar

UTC = timezone.utc


class TestMarketOpenHoliday(unittest.TestCase):
    """market_open() must stay quiet over Christmas/New Year."""

    def test_christmas_day_closed(self):
        # 25 Dec 2026 12:00 NY
        t = datetime(2026, 12, 25, 17, 0, tzinfo=UTC)
        self.assertFalse(market_open(t, "EURUSD"))

    def test_new_years_day_closed(self):
        # 1 Jan 2027 12:00 NY
        t = datetime(2027, 1, 1, 17, 0, tzinfo=UTC)
        self.assertFalse(market_open(t, "EURUSD"))

    def test_christmas_eve_evening_closed(self):
        # 24 Dec 2026 from 17:00 NY = 22:00 UTC (EST)
        t = datetime(2026, 12, 24, 22, 0, tzinfo=UTC)
        self.assertFalse(market_open(t, "EURUSD"))

    def test_christmas_eve_before_evening_open(self):
        # 24 Dec 2026 12:00 NY = 17:00 UTC (EST)
        t = datetime(2026, 12, 24, 17, 0, tzinfo=UTC)
        self.assertTrue(market_open(t, "EURUSD"))

    def test_new_years_eve_evening_closed(self):
        # 31 Dec 2026 from 17:00 NY = 22:00 UTC (EST)
        t = datetime(2026, 12, 31, 22, 0, tzinfo=UTC)
        self.assertFalse(market_open(t, "EURUSD"))

    def test_metals_close_early_christmas_eve(self):
        # XAUUSD closes 13:45 NY on 24 Dec
        t_just_before = datetime(2026, 12, 24, 18, 30, tzinfo=UTC)  # 13:30 NY
        t_at_close = datetime(2026, 12, 24, 18, 45, tzinfo=UTC)     # 13:45 NY
        t_after = datetime(2026, 12, 24, 19, 0, tzinfo=UTC)         # 14:00 NY
        self.assertTrue(market_open(t_just_before, "XAUUSD"))
        self.assertFalse(market_open(t_at_close, "XAUUSD"))
        self.assertFalse(market_open(t_after, "XAUUSD"))

    def test_fx_still_open_christmas_eve_afternoon(self):
        # EURUSD stays open until 17:00 NY on 24 Dec
        t = datetime(2026, 12, 24, 20, 0, tzinfo=UTC)  # 15:00 NY
        self.assertTrue(market_open(t, "EURUSD"))


if __name__ == "__main__":
    unittest.main()

import lzma
import struct
import unittest
from datetime import datetime, timezone

from crt_spotter.providers.csvfile import parse_csv_text
from crt_spotter.providers.dukascopy import parse_bi5_candles, price_scale
from crt_spotter.providers.massive import parse_aggs
from crt_spotter.providers.twelvedata import parse_time_series, td_symbol
from crt_spotter.providers.yahoo import parse_chart, yahoo_symbol

UTC = timezone.utc


class TestParsers(unittest.TestCase):
    def test_yahoo_parse_and_symbol_map(self):
        self.assertEqual(yahoo_symbol("EURUSD"), "EURUSD=X")
        self.assertEqual(yahoo_symbol("XAUUSD"), "GC=F")  # labelled proxy
        payload = {"chart": {"result": [{
            "timestamp": [1700000000, 1700000900],
            "indicators": {"quote": [{
                "open": [1.10, None], "high": [1.11, 1.12],
                "low": [1.09, 1.10], "close": [1.105, 1.11]}]},
        }]}}
        bars = parse_chart(payload, "EURUSD", "EURUSD=X", 15)
        self.assertEqual(len(bars), 1)  # null bar dropped, not filled
        self.assertEqual(bars[0].close, 1.105)

    def test_twelvedata_parse(self):
        self.assertEqual(td_symbol("XAUUSD"), "XAU/USD")
        payload = {"values": [
            {"datetime": "2026-12-01 00:15:00", "open": "1.10",
             "high": "1.11", "low": "1.09", "close": "1.105"},
            {"datetime": "2026-12-01 00:00:00", "open": "1.09",
             "high": "1.10", "low": "1.08", "close": "1.10"},
        ]}
        bars = parse_time_series(payload, "EURUSD")
        self.assertEqual([b.close for b in bars], [1.10, 1.105])

    def test_massive_parse(self):
        payload = {"results": [{"t": 1700000000000, "o": 1.1, "h": 1.11,
                                "l": 1.09, "c": 1.105}]}
        bars = parse_aggs(payload, "EURUSD")
        self.assertEqual(bars[0].source_symbol, "C:EURUSD")

    def test_dukascopy_bi5_parse(self):
        # open, close, low, high order in the record
        rec = struct.pack(">IIIIIf", 0, 110000, 110500, 109000, 111000, 1.0)
        flat = struct.pack(">IIIIIf", 60, 0, 0, 0, 0, 0.0)
        data = lzma.compress(rec + flat)
        rows = parse_bi5_candles(data, datetime(2026, 12, 1, tzinfo=UTC),
                                 price_scale("EURUSD"))
        self.assertEqual(len(rows), 1)  # flat placeholder dropped
        _t, o, h, l, c = rows[0]
        self.assertEqual((o, h, l, c), (1.10, 1.11, 1.09, 1.105))

    def test_csv_parse(self):
        text = ("timestamp,open,high,low,close,spread\n"
                "2026-12-01T00:00:00Z,1.10,1.11,1.09,1.105,0.00012\n")
        bars = parse_csv_text(text, "EURUSD")
        self.assertEqual(bars[0].spread, 0.00012)


if __name__ == "__main__":
    unittest.main()

import unittest

from crt_spotter.engine import check_heads_up, evaluate_c2, scan_candles
from tests.helpers import candle, cfg

# C1 range 1.1000-1.1100, EQ 1.1050. Threshold max(2 ticks, spread)
# = max(0.00002, 0.00010) = 0.00010.
C1 = lambda: candle(0, 1.1050, 1.1100, 1.1000, 1.1060)


class TestEvaluate(unittest.TestCase):
    def test_bullish_setup_crl_swept(self):
        c2 = candle(1, 1.1040, 1.1090, 1.0985, 1.1070)
        kind, setup = evaluate_c2(C1(), c2, cfg())
        self.assertEqual(kind, "setup")
        self.assertEqual(setup.direction, "bullish")
        self.assertEqual(setup.eq, 1.1050)
        self.assertAlmostEqual(setup.sweep_depth, 0.0015)
        self.assertAlmostEqual(setup.sweep_depth_pct, 15.0)

    def test_bearish_setup_crh_swept(self):
        c2 = candle(1, 1.1060, 1.1118, 1.1010, 1.1030)
        kind, setup = evaluate_c2(C1(), c2, cfg())
        self.assertEqual(kind, "setup")
        self.assertEqual(setup.direction, "bearish")

    def test_double_sweep_rejected(self):
        c2 = candle(1, 1.1050, 1.1120, 1.0980, 1.1050)
        kind, reason = evaluate_c2(C1(), c2, cfg())
        self.assertEqual(kind, "invalid")

    def test_breakout_close_rejected(self):
        c2 = candle(1, 1.1040, 1.1090, 1.0985, 1.0995)  # closes below CRL
        kind, _ = evaluate_c2(C1(), c2, cfg())
        self.assertEqual(kind, "invalid")
        c2b = candle(1, 1.1060, 1.1120, 1.1010, 1.1105)  # closes above CRH
        kind, _ = evaluate_c2(C1(), c2b, cfg())
        self.assertEqual(kind, "invalid")

    def test_touch_only_rejected(self):
        c2 = candle(1, 1.1040, 1.1100, 1.1000, 1.1050)  # touches both, no beyond
        kind, _ = evaluate_c2(C1(), c2, cfg())
        self.assertEqual(kind, "inside")
        # Beyond by less than threshold (5 pips*0.1) is not a sweep.
        c2b = candle(1, 1.1040, 1.1090, 1.09995, 1.1070)
        kind, _ = evaluate_c2(C1(), c2b, cfg())
        self.assertEqual(kind, "invalid")

    def test_close_exactly_on_boundary_rejected(self):
        c2 = candle(1, 1.1040, 1.1090, 1.0985, 1.1000)  # close == CRL
        kind, _ = evaluate_c2(C1(), c2, cfg())
        self.assertEqual(kind, "invalid")


class TestScan(unittest.TestCase):
    def test_inside_candles_keep_same_c1(self):
        candles = [C1(),
                   candle(1, 1.1040, 1.1080, 1.1020, 1.1050),  # inside
                   candle(2, 1.1050, 1.1090, 1.1030, 1.1060),  # inside
                   candle(3, 1.1040, 1.1090, 1.0985, 1.1070),  # sweep
                   candle(4, 1.1070, 1.1120, 1.1060, 1.1110)]  # C3
        setups = scan_candles(candles, cfg())
        self.assertEqual(len(setups), 1)
        self.assertEqual(setups[0].inside_candles, 2)
        self.assertEqual(setups[0].c3_open, candles[4].open_time)

    def test_inside_expiry_drops_c1(self):
        inside = [candle(i, 1.1040, 1.1080, 1.1020, 1.1050)
                  for i in range(1, 8)]  # 7 inside candles, max 5
        sweep_of_original = candle(8, 1.1040, 1.1090, 1.0985, 1.1070)
        setups = scan_candles([C1()] + inside + [sweep_of_original], cfg())
        # Original C1 expired; sweep is judged vs a later inside candle
        # (range 1.1020-1.1080): low 1.0985 sweeps, close 1.1070 inside,
        # high 1.1090 also beyond 1.1080 -> double sweep -> no setup.
        self.assertEqual(setups, [])

    def test_no_overlap_after_setup(self):
        candles = [C1(),
                   candle(1, 1.1040, 1.1090, 1.0985, 1.1070),  # setup
                   candle(2, 1.1070, 1.1120, 1.0980, 1.1080),  # C3, ignored
                   candle(3, 1.1080, 1.1090, 1.1000, 1.1050)]
        setups = scan_candles(candles, cfg())
        self.assertEqual(len(setups), 1)

    def test_weekly_timeframe(self):
        candles = [candle(0, 1.1050, 1.1100, 1.1000, 1.1060, "weekly"),
                   candle(7, 1.1040, 1.1090, 1.0985, 1.1070, "weekly")]
        setups = scan_candles(candles, cfg())
        self.assertEqual(len(setups), 1)
        self.assertEqual(setups[0].timeframe, "weekly")


class TestHeadsUp(unittest.TestCase):
    def test_heads_up_when_swept_and_open(self):
        forming = candle(1, 1.1040, 1.1090, 1.0985, 1.1020)
        hu = check_heads_up(C1(), forming, cfg())
        self.assertIsNotNone(hu)
        self.assertEqual(hu.direction, "bullish")

    def test_no_heads_up_before_sweep_or_double(self):
        self.assertIsNone(check_heads_up(
            C1(), candle(1, 1.1040, 1.1080, 1.1020, 1.1050), cfg()))
        self.assertIsNone(check_heads_up(
            C1(), candle(1, 1.1050, 1.1120, 1.0980, 1.1050), cfg()))


if __name__ == "__main__":
    unittest.main()

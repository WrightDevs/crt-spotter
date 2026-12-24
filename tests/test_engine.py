import unittest

from crt_spotter.engine import (check_heads_up, current_c1, evaluate_c2,
                                scan_candles)
from crt_spotter.models import Setup
from crt_spotter.scanner import _is_invalidated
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

    def test_chained_c3_sweeps_c2_high_bearish(self):
        # C1 -> C2 bullish setup; C3 sweeps C2's high, closes inside -> bearish chain
        c2 = candle(1, 1.1060, 1.1090, 1.0985, 1.1070)
        c3 = candle(2, 1.1070, 1.1118, 1.1010, 1.1030)
        setups = scan_candles([C1(), c2, c3], cfg())
        self.assertEqual(len(setups), 2)
        self.assertEqual(setups[0].direction, "bullish")
        self.assertEqual(setups[1].direction, "bearish")
        # Chained setup's C1 is C2: CRH/CRL equal C2's high/low
        self.assertEqual(setups[1].crh, c2.high)
        self.assertEqual(setups[1].crl, c2.low)
        self.assertEqual(setups[1].c1_open, c2.open_time)
        # First setup's C3 open is C2's close time
        self.assertEqual(setups[0].c3_open, c2.close_time)

    def test_chained_c3_sweeps_c2_low_bullish(self):
        # C1 -> C2 bearish setup; C3 sweeps C2's low, closes inside -> bullish chain
        c2 = candle(1, 1.1060, 1.1118, 1.1010, 1.1030)
        c3 = candle(2, 1.1030, 1.1050, 1.0985, 1.1040)
        setups = scan_candles([C1(), c2, c3], cfg())
        self.assertEqual(len(setups), 2)
        self.assertEqual(setups[0].direction, "bearish")
        self.assertEqual(setups[1].direction, "bullish")
        self.assertEqual(setups[1].crh, c2.high)
        self.assertEqual(setups[1].crl, c2.low)

    def test_c3_inside_c2_stays_range_then_confirms(self):
        # C3 inside C2 -> no setup yet, C2 stays range.
        # C4 sweeps C2's low, with one inside candle (C3).
        c2 = candle(1, 1.1040, 1.1090, 1.0985, 1.1070)
        c3 = candle(2, 1.1070, 1.1080, 1.1020, 1.1050)   # inside C2
        c4 = candle(3, 1.1050, 1.1080, 1.0980, 1.1060)   # sweeps C2 CRL, closes inside
        setups = scan_candles([C1(), c2, c3, c4], cfg())
        self.assertEqual(len(setups), 2)
        self.assertEqual(setups[1].direction, "bullish")
        self.assertEqual(setups[1].inside_candles, 1)

    def test_c3_closes_outside_c2_no_chain(self):
        # C3 sweeps C2's high but closes outside C2 -> invalid, no chained setup
        c2 = candle(1, 1.1040, 1.1090, 1.0985, 1.1070)
        c3 = candle(2, 1.1070, 1.1120, 1.1015, 1.1119)   # sweeps C2 high, closes outside
        setups = scan_candles([C1(), c2, c3], cfg())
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


class TestChainedCRT(unittest.TestCase):
    """C3 must be evaluated against C2 after a setup fires."""

    def test_c3_sweeps_c2_high_bearish_chain(self):
        # C1 -> C2 bullish setup; C3 sweeps C2's high -> bearish chain
        candles = [
            C1(),                                                     # day 0
            candle(1, 1.1060, 1.1090, 1.0985, 1.1070),              # C2: sweeps CRL, closes inside -> setup
            candle(2, 1.1070, 1.1118, 1.1010, 1.1030),              # C3: sweeps C2 high, closes inside -> chain
        ]
        setups = scan_candles(candles, cfg())
        self.assertEqual(len(setups), 2)
        self.assertEqual(setups[0].direction, "bullish")
        self.assertEqual(setups[1].direction, "bearish")
        self.assertEqual(setups[1].c1_open, setups[0].c2_open)      # C2 is chained C1
        self.assertIsNotNone(setups[0].c3_close_time)               # C3 close recorded on setup 1

    def test_c3_sweeps_c2_low_bullish_chain(self):
        # C1 -> C2 bearish setup; C3 sweeps C2's low -> bullish chain
        candles = [
            C1(),                                                     # day 0
            candle(1, 1.1060, 1.1118, 1.1010, 1.1030),              # C2: sweeps CRH, closes inside -> setup
            candle(2, 1.1030, 1.1050, 1.0985, 1.1040),              # C3: sweeps C2 low, closes inside -> chain
        ]
        setups = scan_candles(candles, cfg())
        self.assertEqual(len(setups), 2)
        self.assertEqual(setups[0].direction, "bearish")
        self.assertEqual(setups[1].direction, "bullish")
        self.assertEqual(setups[1].c1_open, setups[0].c2_open)

    def test_c3_inside_c2_no_setup(self):
        # C3 inside C2 -> no setup, C2 stays range for next candle
        candles = [
            C1(),
            candle(1, 1.1040, 1.1090, 1.0985, 1.1070),              # setup
            candle(2, 1.1070, 1.1080, 1.1020, 1.1050),              # C3 inside C2
            candle(3, 1.1050, 1.1080, 1.0980, 1.1060),              # C4 sweeps C2 CRL -> setup
        ]
        setups = scan_candles(candles, cfg())
        self.assertEqual(len(setups), 2)
        self.assertEqual(setups[1].direction, "bullish")

    def test_c3_closes_outside_c2_invalid(self):
        # C3 closes outside C2 -> invalid, C3 becomes next C1
        candles = [
            C1(),
            candle(1, 1.1040, 1.1090, 1.0985, 1.1070),              # setup
            candle(2, 1.1070, 1.1120, 1.1015, 1.1119),              # C3: sweeps C2 high but closes outside
            candle(3, 1.1119, 1.1120, 1.1100, 1.1105),              # C4: inside C3
        ]
        setups = scan_candles(candles, cfg())
        self.assertEqual(len(setups), 1)

    def test_two_chained_setups_both_alert(self):
        # Original + chained, both returned
        candles = [
            C1(),
            candle(1, 1.1040, 1.1090, 1.0985, 1.1070),              # setup 1 (bullish)
            candle(2, 1.1070, 1.1118, 1.1010, 1.1030),              # C3 sweeps C2 high -> setup 2 (bearish)
        ]
        setups = scan_candles(candles, cfg())
        self.assertEqual(len(setups), 2)


class TestHeadsUpDuringC3(unittest.TestCase):
    """current_c1 must return C2 while C3 is forming."""

    def test_heads_up_during_c3_against_c2(self):
        # After setup, C3 is forming. Closed candles = [C1, C2];
        # current_c1 returns C2 as the live range for heads-up.
        closed = [
            C1(),
            candle(1, 1.1040, 1.1090, 1.0985, 1.1070),              # setup
        ]
        c1, _ = current_c1(closed, cfg())
        self.assertIsNotNone(c1)
        self.assertEqual(c1.open_time, closed[1].open_time)        # C2 is live range
        # C3 forming: sweeps C2's high
        forming = candle(2, 1.1070, 1.1095, 1.1000, 1.1040)
        hu = check_heads_up(c1, forming, cfg())
        self.assertIsNotNone(hu)
        self.assertEqual(hu.direction, "bearish")


class TestInvalidation(unittest.TestCase):
    """Invalidation: C3 re-sweeping the swept side kills a setup."""

    def _make_setup(self, crh, crl, direction="bearish"):
        c1 = candle(0, (crh + crl) / 2, crh, crl, (crh + crl) / 2)
        c2 = candle(1, (crh + crl) / 2, crh, crl, (crh + crl) / 2)
        return c1, c2

    def test_bearish_invalidated_no_alert(self):
        """C3 high above CRH + threshold -> invalidated, no setup alert."""
        c1 = candle(0, 1.1050, 1.1100, 1.1000, 1.1060)
        c2 = candle(1, 1.1060, 1.1118, 1.1010, 1.1030)  # sweeps CRH -> bearish setup
        c3 = candle(2, 1.1030, 1.1125, 1.1005, 1.1040)  # C3 high > CRH + threshold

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
        invalidated, extreme = _is_invalidated(setup, [c3], cfg())
        self.assertTrue(invalidated)
        self.assertEqual(extreme, c3.high)

    def test_bullish_invalidated_no_alert(self):
        """C3 low below CRL - threshold -> invalidated, no setup alert."""
        c1 = candle(0, 1.1050, 1.1100, 1.1000, 1.1060)
        c2 = candle(1, 1.1040, 1.1090, 1.0985, 1.1070)  # sweeps CRL -> bullish setup
        c3 = candle(2, 1.1070, 1.1095, 1.0975, 1.1040)  # C3 low < CRL - threshold

        setup = Setup(
            symbol="EURUSD", timeframe="daily", direction="bullish",
            c1_open=c1.open_time, c1_close=c1.close_time,
            crh=c1.high, crl=c1.low, eq=c1.eq,
            c2_open=c2.open_time, c2_close_time=c2.close_time,
            c2_close=c2.close,
            sweep_extreme=c2.low,
            sweep_depth=0.0015, sweep_depth_pct=15.0,
            c3_open=c3.open_time, c3_close_time=None,
        )
        invalidated, extreme = _is_invalidated(setup, [c3], cfg())
        self.assertTrue(invalidated)
        self.assertEqual(extreme, c3.low)

    def test_c3_touches_crh_within_threshold_not_invalidated(self):
        """C3 touches CRH but stays within threshold -> setup still valid."""
        c1 = candle(0, 1.1050, 1.1100, 1.1000, 1.1060)
        c2 = candle(1, 1.1060, 1.1118, 1.1010, 1.1030)  # sweeps CRH -> bearish setup
        c3 = candle(2, 1.1030, 1.11005, 1.1015, 1.1040)  # high barely above CRH, within threshold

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
        invalidated, extreme = _is_invalidated(setup, [c3], cfg())
        self.assertFalse(invalidated)

    def test_eurgbp_weekly_regression(self):
        """EURGBP Weekly bearish: C3 re-swept above CRH -> invalidated, no alert.
        C1 week of 2026-12-06: CRH 0.83801, CRL 0.83215.
        C2 week of 2026-12-13: swept to 0.84135, closed inside at 0.83524.
        C3 re-swept above CRH ~0.8388 -> invalidated."""
        c1 = candle(0, 0.83508, 0.83801, 0.83215, 0.83700, symbol="EURGBP")
        c2 = candle(1, 0.83700, 0.84135, 0.83200, 0.83524, symbol="EURGBP")
        c3 = candle(2, 0.83524, 0.83880, 0.83300, 0.83700, symbol="EURGBP")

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
        invalidated, extreme = _is_invalidated(setup, [c3], cfg())
        self.assertTrue(invalidated)
        self.assertEqual(extreme, c3.high)


if __name__ == "__main__":
    unittest.main()

"""CRT detection state machine (user-approved rules, 2026-12-24).

Per symbol + timeframe, candles are consumed in order with no overlap:
  C1 = a closed candle defining CRH/CRL/EQ.
  Following candles are evaluated as candidate C2:
    - inside C1            -> keep waiting, up to max_inside_candles
    - sweeps ONE side by >= max(2 ticks, spread), other side untouched,
      closes strictly back inside -> SETUP (bullish if CRL swept,
      bearish if CRH swept). Next candle is C3; after C3 closes it
      becomes the next C1 candidate.
    - anything else (both sides traded beyond, close outside, sweep
      shallower than threshold) -> C1 dropped, that candle becomes
      the next C1 candidate.
"""
from __future__ import annotations

from .config import Config
from .models import Candle, HeadsUp, Setup

EPS = 1e-12


def _sweep_bar(c2: Candle, direction: str):
    if not c2.bars:
        return None
    if direction == "bullish":
        return min(c2.bars, key=lambda b: b.low)
    return max(c2.bars, key=lambda b: b.high)


def evaluate_c2(c1: Candle, c2: Candle, cfg: Config):
    """Classify c2 against c1.

    Returns one of:
      ("inside", None) ("setup", Setup) ("invalid", reason)
    """
    crh, crl = c1.high, c1.low
    threshold = cfg.spread_floor(c1.symbol, c2.spread or c1.spread)
    swept_low = (crl - c2.low) >= threshold - EPS
    swept_high = (c2.high - crh) >= threshold - EPS
    beyond_low = c2.low < crl - EPS
    beyond_high = c2.high > crh + EPS

    if not beyond_low and not beyond_high:
        return "inside", None
    if beyond_low and beyond_high:
        return "invalid", "both sides traded beyond C1"
    if swept_low and not beyond_high:
        direction, extreme = "bullish", c2.low
    elif swept_high and not beyond_low:
        direction, extreme = "bearish", c2.high
    else:
        return "invalid", "sweep shallower than max(2 ticks, spread)"
    if not (crl < c2.close < crh):
        return "invalid", "C2 closed outside C1 (breakout)"

    bar = _sweep_bar(c2, direction)
    depth = abs(extreme - (crl if direction == "bullish" else crh))
    setup = Setup(
        symbol=c1.symbol,
        timeframe=c1.timeframe,
        direction=direction,
        c1_open=c1.open_time, c1_close=c1.close_time,
        crh=crh, crl=crl, eq=c1.eq,
        c2_open=c2.open_time, c2_close_time=c2.close_time,
        c2_close=c2.close,
        sweep_extreme=extreme,
        sweep_depth=depth,
        sweep_depth_pct=100.0 * depth / c1.range_size if c1.range_size else 0.0,
        sweep_time=bar.open_time if bar else None,
        spread_at_sweep=(bar.spread if bar and bar.spread else c2.spread),
        threshold=threshold,
    )
    return "setup", setup


def scan_candles(candles: list[Candle], cfg: Config) -> list[Setup]:
    """Run the state machine over closed candles (chronological)."""
    setups: list[Setup] = []
    c1: Candle | None = None
    inside_count = 0
    pending_c3_for: Setup | None = None

    for candle in candles:
        if pending_c3_for is not None:
            # This candle is C3. Record it, then it becomes next C1.
            pending_c3_for.c3_open = candle.open_time
            pending_c3_for.c3_close_time = candle.close_time
            pending_c3_for = None
            c1 = candle
            inside_count = 0
            continue
        if c1 is None:
            c1 = candle
            inside_count = 0
            continue
        kind, payload = evaluate_c2(c1, candle, cfg)
        if kind == "inside":
            inside_count += 1
            if inside_count > cfg.max_inside_candles:
                c1 = candle  # expired; this candle is the next C1
                inside_count = 0
            continue
        if kind == "setup":
            payload.inside_candles = inside_count
            # C3 opens when C2 closes, even if C3 has not closed yet.
            payload.c3_open = candle.close_time
            setups.append(payload)
            pending_c3_for = payload
            c1 = None
            inside_count = 0
            continue
        # invalid: candidate candle becomes the next C1
        c1 = candle
        inside_count = 0
    return setups


def current_c1(candles: list[Candle], cfg: Config):
    """Replay the state machine and return the live (c1, inside_count)
    that the currently-forming candle will be judged against, or
    (None, 0) if the next candle is a C3 / fresh C1."""
    c1: Candle | None = None
    inside_count = 0
    pending_c3 = False
    for candle in candles:
        if pending_c3:
            pending_c3 = False
            c1 = candle
            inside_count = 0
            continue
        if c1 is None:
            c1 = candle
            inside_count = 0
            continue
        kind, _ = evaluate_c2(c1, candle, cfg)
        if kind == "inside":
            inside_count += 1
            if inside_count > cfg.max_inside_candles:
                c1 = candle
                inside_count = 0
        elif kind == "setup":
            pending_c3 = True
            c1 = None
            inside_count = 0
        else:
            c1 = candle
            inside_count = 0
    if pending_c3:
        return None, 0
    return c1, inside_count


def check_heads_up(c1: Candle, forming: Candle, cfg: Config) -> HeadsUp | None:
    """Heads-up: forming C2 has swept one side (other untouched) but
    has not closed yet. Caller dedups to at most once per setup."""
    threshold = cfg.spread_floor(c1.symbol, forming.spread or c1.spread)
    swept_low = (c1.low - forming.low) >= threshold - EPS
    swept_high = (forming.high - c1.high) >= threshold - EPS
    beyond_low = forming.low < c1.low - EPS
    beyond_high = forming.high > c1.high + EPS
    if swept_low and not beyond_high:
        direction, extreme = "bullish", forming.low
    elif swept_high and not beyond_low:
        direction, extreme = "bearish", forming.high
    else:
        return None
    bar = _sweep_bar(forming, direction)
    return HeadsUp(
        symbol=c1.symbol, timeframe=c1.timeframe, direction=direction,
        c1_open=c1.open_time, crh=c1.high, crl=c1.low, eq=c1.eq,
        sweep_extreme=extreme,
        sweep_time=bar.open_time if bar else None,
    )

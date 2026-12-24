"""Descriptive tags only. Tags never filter a setup in or out."""
from __future__ import annotations

from .config import Config
from .models import Candle, Setup
from .timeutil import session_tag


def _prior_level_tag(setup: Setup, history: list[Candle], lookback: int) -> str:
    prior = [c for c in history if c.close_time <= setup.c1_open][-lookback:]
    if not prior:
        return "no (no history)"
    if setup.direction == "bullish":
        level_candle = min(prior, key=lambda c: c.low)
        if setup.sweep_extreme <= level_candle.low:
            return f"yes, prior low {level_candle.low:g} ({level_candle.open_time.date()})"
        return "no"
    level_candle = max(prior, key=lambda c: c.high)
    if setup.sweep_extreme >= level_candle.high:
        return f"yes, prior high {level_candle.high:g} ({level_candle.open_time.date()})"
    return "no"


def find_fvgs(candles: list[Candle]):
    """3-candle fair value gaps: (formed_close_time, low, high, kind)."""
    fvgs = []
    for a, _b, c in zip(candles, candles[1:], candles[2:]):
        if c.low > a.high:
            fvgs.append((c.close_time, a.high, c.low, "bullish FVG"))
        elif c.high < a.low:
            fvgs.append((c.close_time, c.high, a.low, "bearish FVG"))
    return fvgs


def _fvg_tag(setup: Setup, htf_candles: list[Candle], lookback: int) -> str:
    prior = [c for c in htf_candles if c.close_time <= setup.c2_open]
    for formed, low, high, kind in reversed(find_fvgs(prior[-lookback - 2:])):
        if low <= setup.sweep_extreme <= high:
            return f"yes, HTF {kind} {low:g}-{high:g} ({formed.date()})"
    return "no"


def apply_tags(setup: Setup, *, same_tf_history: list[Candle],
               htf_candles: list[Candle], last_weekly: Setup | None,
               cfg: Config) -> Setup:
    tf = setup.timeframe
    setup.tags = {
        "prior_level": _prior_level_tag(
            setup, same_tf_history, cfg.prior_level_lookback.get(tf, 20)),
        "htf_fvg": _fvg_tag(setup, htf_candles, cfg.fvg_lookback.get(tf, 12)),
        "weekly_agreement": (
            "no prior weekly setup" if last_weekly is None else
            "agrees with last weekly setup"
            if last_weekly.direction == setup.direction
            else "disagrees with last weekly setup"),
        "sweep_session": session_tag(setup.sweep_time) if setup.sweep_time else "unknown",
    }
    return setup

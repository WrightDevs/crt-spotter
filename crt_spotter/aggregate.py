from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta

from .models import Bar, Candle
from .timeutil import bucket


def expected_bars(open_utc: datetime, close_utc: datetime,
                  interval_minutes: int) -> int:
    """Rough expected intraday bar count, excluding the weekend gap."""
    total = 0
    t = open_utc
    step = timedelta(minutes=interval_minutes)
    while t < close_utc:
        if bucket(t, "daily") is not None:
            total += 1
        t += step
    return total


def aggregate(bars: list[Bar], timeframe: str,
              now: datetime | None = None) -> list[Candle]:
    """Build Daily/Weekly candles from intraday bars (17:00 NY anchor).

    Bars in the weekend gap are skipped. Only candles whose close time
    has passed are marked complete by coverage; callers filter on
    close_time <= now for confirmed signals.
    """
    groups: "OrderedDict[datetime, list[Bar]]" = OrderedDict()
    spans: dict[datetime, datetime] = {}
    for bar in sorted(bars, key=lambda b: b.open_time):
        span = bucket(bar.open_time, timeframe)
        if span is None:
            continue
        open_utc, close_utc = span
        groups.setdefault(open_utc, []).append(bar)
        spans[open_utc] = close_utc

    candles = []
    for open_utc, group in groups.items():
        close_utc = spans[open_utc]
        interval = min(b.interval_minutes for b in group)
        exp = expected_bars(open_utc, close_utc, interval)
        # Count coverage in units of the finest interval present.
        covered = sum(b.interval_minutes // interval for b in group)
        spreads = [b.spread for b in group if b.spread]
        candles.append(Candle(
            symbol=group[0].symbol,
            timeframe=timeframe,
            open_time=open_utc,
            close_time=close_utc,
            open=group[0].open,
            high=max(b.high for b in group),
            low=min(b.low for b in group),
            close=group[-1].close,
            bars=group,
            coverage=min(1.0, covered / exp) if exp else 0.0,
            spread=spreads[-1] if spreads else None,
        ))
    return candles


def closed_candles(candles: list[Candle], now: datetime,
                   min_coverage: float = 0.30) -> list[Candle]:
    """Candles confirmed closed by `now` with enough data to trust.

    Low-coverage candles (data gaps, holidays) are excluded rather than
    silently treated as real ranges; the caller can report the gap.
    """
    return [c for c in candles
            if c.close_time <= now and c.coverage >= min_coverage]


def aggregate_monthly(daily: list[Candle]) -> list[Candle]:
    """Monthly candles from daily candles (for weekly setups' HTF FVG tag)."""
    from .timeutil import NY
    groups: dict = {}
    for c in daily:
        key = (c.close_time.astimezone(NY).year,
               c.close_time.astimezone(NY).month)
        groups.setdefault(key, []).append(c)
    out = []
    for key in sorted(groups):
        g = groups[key]
        out.append(Candle(
            symbol=g[0].symbol, timeframe="monthly",
            open_time=g[0].open_time, close_time=g[-1].close_time,
            open=g[0].open, high=max(c.high for c in g),
            low=min(c.low for c in g), close=g[-1].close,
            bars=[], coverage=1.0))
    return out

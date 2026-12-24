"""Dukascopy public historical feed (free, bid + ask 1m candles).

Downloads .bi5 (LZMA) 1-minute BID and ASK candle files per day and
builds 15m mid bars with observed spread. Excellent for historical
proof runs; it is a historical feed, not a live streaming API, and
the server rate-limits (HTTP 503) under load, so requests are cached
on disk and throttled. Check Dukascopy's terms for your use.
"""
from __future__ import annotations

import lzma
import struct
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..models import Bar
from .base import FetchResult, Provider, ProviderError

# Price scale (integer units per 1.0) per instrument family.
def price_scale(symbol: str) -> int:
    if symbol.endswith("JPY"):
        return 1000
    if symbol in ("XAUUSD", "XAGUSD"):
        return 1000
    return 100000


def parse_bi5_candles(data: bytes, day_start: datetime,
                      scale: int) -> list[tuple]:
    """Decode one day of 1m candles.

    Record: >IIIIIf  (seconds offset, open, close, low, high, volume)
    with prices as integers scaled by `scale`. Flat/zero records
    (weekend placeholders) are dropped.
    """
    raw = lzma.decompress(data)
    out = []
    for i in range(len(raw) // 24):
        offset, o, c, l, h, _vol = struct.unpack(
            ">IIIIIf", raw[i * 24:(i + 1) * 24])
        if o == 0:
            continue
        out.append((day_start + timedelta(seconds=offset),
                    o / scale, h / scale, l / scale, c / scale))
    return out


class DukascopyProvider(Provider):
    name = "dukascopy"

    def __init__(self, cfg):
        super().__init__(cfg)
        self.cache = cfg.root / "data" / "cache" / "dukascopy"
        self.cache.mkdir(parents=True, exist_ok=True)

    def _day_file(self, symbol: str, side: str, day: datetime) -> bytes:
        # Path month is zero-indexed (January = 00).
        rel = (f"{symbol}/{day.year}/{day.month - 1:02d}/{day.day:02d}/"
               f"{side}_candles_min_1.bi5")
        cached = self.cache / rel
        if cached.exists():
            return cached.read_bytes()
        data = self.http_get(
            f"https://datafeed.dukascopy.com/datafeed/{rel}", retries=4)
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(data)
        time.sleep(0.35)  # be polite; server 503s under load
        return data

    def fetch_bars(self, symbol: str, start: datetime,
                   end: datetime) -> FetchResult:
        scale = price_scale(symbol)
        minutes: dict[datetime, dict] = {}
        day = start.replace(hour=0, minute=0, second=0, microsecond=0)
        errors = []
        while day <= end:
            if day.weekday() != 5:  # Saturday: no data
                for side in ("BID", "ASK"):
                    try:
                        data = self._day_file(symbol, side, day)
                    except ProviderError as e:
                        errors.append(f"{day.date()} {side}: {e}")
                        continue
                    for t, o, h, l, c in parse_bi5_candles(data, day, scale):
                        minutes.setdefault(t, {})[side] = (o, h, l, c)
            day += timedelta(days=1)
        # Build 15m mid bars from 1m bid/ask.
        buckets: dict[datetime, list] = {}
        for t in sorted(minutes):
            sides = minutes[t]
            if "BID" not in sides:
                continue
            bid = sides["BID"]
            ask = sides.get("ASK", bid)
            mid = tuple((bid[i] + ask[i]) / 2 for i in range(4))
            spread = ask[3] - bid[3]
            bucket = t.replace(minute=(t.minute // 15) * 15,
                               second=0, microsecond=0)
            buckets.setdefault(bucket, []).append((mid, spread))
        bars = []
        for bucket in sorted(buckets):
            rows = buckets[bucket]
            bars.append(Bar(
                symbol=symbol, open_time=bucket,
                open=rows[0][0][0], high=max(r[0][1] for r in rows),
                low=min(r[0][2] for r in rows), close=rows[-1][0][3],
                spread=rows[-1][1], source_symbol=symbol,
                interval_minutes=15))
        bars = [b for b in bars if start <= b.open_time <= end]
        if not bars:
            raise ProviderError(
                f"dukascopy: no bars for {symbol} ({'; '.join(errors[:3])})")
        notes = [f"{len(errors)} day-file errors"] if errors else []
        return FetchResult(
            bars=bars, source="dukascopy", source_symbol=symbol,
            price_basis="mid of bid/ask, observed spread", notes=notes)

"""Twelve Data provider. Key from TWELVEDATA_API_KEY env var.

Covers all 12 symbols incl. XAU/USD and XAG/USD at 15min. time_series
returns mid-style OHLC without bid/ask spread. Free Basic tier is
8 credits/min, 800/day, personal/non-commercial use; paid Grow starts
around $29/mo (verify current pricing/licence before relying on it).
"""
from __future__ import annotations

import os
import urllib.parse
from datetime import datetime, timezone

from ..models import Bar
from .base import FetchResult, Provider, ProviderError


def td_symbol(symbol: str) -> str:
    return symbol[:3] + "/" + symbol[3:]


def parse_time_series(payload: dict, symbol: str) -> list[Bar]:
    if payload.get("status") == "error":
        msg = payload.get("message", "")
        if "429" in msg or "rate" in msg.lower() or "limit" in msg.lower():
            raise ProviderError(f"twelvedata: rate-limited: {msg}")
        raise ProviderError(f"twelvedata: {msg}")
    bars = []
    for row in payload.get("values", []):
        t = datetime.strptime(row["datetime"], "%Y-%m-%d %H:%M:%S")
        bars.append(Bar(
            symbol=symbol, open_time=t.replace(tzinfo=timezone.utc),
            open=float(row["open"]), high=float(row["high"]),
            low=float(row["low"]), close=float(row["close"]),
            spread=None, source_symbol=td_symbol(symbol),
            interval_minutes=15))
    return sorted(bars, key=lambda b: b.open_time)


class TwelveDataProvider(Provider):
    name = "twelvedata"

    def fetch_bars(self, symbol: str, start: datetime,
                   end: datetime) -> FetchResult:
        key = os.environ.get("TWELVEDATA_API_KEY", "")
        if not key:
            raise ProviderError(
                "TWELVEDATA_API_KEY not set (see README setup)")
        bars: dict[datetime, Bar] = {}
        cursor_end = end
        api_calls = 0
        while cursor_end > start:
            params = urllib.parse.urlencode({
                "symbol": td_symbol(symbol), "interval": "15min",
                "outputsize": 5000, "timezone": "UTC",
                "start_date": start.strftime("%Y-%m-%d %H:%M:%S"),
                "end_date": cursor_end.strftime("%Y-%m-%d %H:%M:%S"),
                "apikey": key,
            })
            try:
                payload = self.http_json(
                    f"https://api.twelvedata.com/time_series?{params}")
            except ProviderError as e:
                if "rate-limited" in str(e):
                    raise  # re-raise rate-limit for scanner to skip
                raise
            api_calls += 1
            got = parse_time_series(payload, symbol)
            if not got:
                break
            for b in got:
                bars[b.open_time] = b
            if got[0].open_time <= start or len(got) < 5000:
                break
            cursor_end = got[0].open_time
        result = [bars[k] for k in sorted(bars) if start <= k <= end]
        if not result:
            raise ProviderError(f"twelvedata: no bars for {symbol}")
        return FetchResult(
            bars=result, source="twelvedata",
            source_symbol=td_symbol(symbol),
            price_basis="mid-style OHLC (no bid/ask spread)",
            api_calls=api_calls)

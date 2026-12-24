"""Massive (ex-Polygon) Currencies provider. Key: MASSIVE_API_KEY.

All 12 symbols incl. C:XAUUSD / C:XAGUSD. Forex bars are built from
bid quotes (bid OHLC, no ask/spread). Currencies Starter ~$49/mo
real-time unlimited calls; Basic free is end-of-day, 5 calls/min.
Individual-use licence; verify current terms.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from ..models import Bar
from .base import FetchResult, Provider, ProviderError


def parse_aggs(payload: dict, symbol: str) -> list[Bar]:
    bars = []
    for row in payload.get("results", []) or []:
        bars.append(Bar(
            symbol=symbol,
            open_time=datetime.fromtimestamp(row["t"] / 1000, timezone.utc),
            open=row["o"], high=row["h"], low=row["l"], close=row["c"],
            spread=None, source_symbol=f"C:{symbol}",
            interval_minutes=15))
    return sorted(bars, key=lambda b: b.open_time)


class MassiveProvider(Provider):
    name = "massive"

    def fetch_bars(self, symbol: str, start: datetime,
                   end: datetime) -> FetchResult:
        key = os.environ.get("MASSIVE_API_KEY", "")
        if not key:
            raise ProviderError("MASSIVE_API_KEY not set (see README setup)")
        url = (f"https://api.massive.com/v2/aggs/ticker/C:{symbol}"
               f"/range/15/minute/{start.date()}/{end.date()}"
               f"?adjusted=true&sort=asc&limit=50000&apiKey={key}")
        bars = []
        while url:
            payload = self.http_json(url)
            bars.extend(parse_aggs(payload, symbol))
            url = payload.get("next_url")
            if url:
                url += f"&apiKey={key}"
        bars = [b for b in bars if start <= b.open_time <= end]
        if not bars:
            raise ProviderError(f"massive: no bars for {symbol}")
        return FetchResult(
            bars=bars, source="massive", source_symbol=f"C:{symbol}",
            price_basis="bid OHLC (no ask/spread)")

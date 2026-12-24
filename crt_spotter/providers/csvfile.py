"""CSV provider: the MT5-collector route.

A small collector on a Windows machine running MetaTrader 5 exports
15m bars per symbol to <csv_dir>/<SYMBOL>.csv with header:
    timestamp,open,high,low,close,spread
timestamp ISO-8601 UTC (e.g. 2026-12-01T00:00:00Z), spread optional
(in price units). This matches the trader's own broker charts; the
collector must convert broker server time to UTC before exporting.
No trading credentials are used by this tool.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

from ..models import Bar
from .base import FetchResult, Provider, ProviderError


def parse_csv_text(text: str, symbol: str) -> list[Bar]:
    bars = []
    for row in csv.DictReader(text.splitlines()):
        ts = row["timestamp"].strip().replace("Z", "+00:00")
        t = datetime.fromisoformat(ts)
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        spread = row.get("spread")
        bars.append(Bar(
            symbol=symbol, open_time=t.astimezone(timezone.utc),
            open=float(row["open"]), high=float(row["high"]),
            low=float(row["low"]), close=float(row["close"]),
            spread=float(spread) if spread else None,
            source_symbol=symbol, interval_minutes=15))
    return sorted(bars, key=lambda b: b.open_time)


class CsvProvider(Provider):
    name = "csv"

    def fetch_bars(self, symbol: str, start: datetime,
                   end: datetime) -> FetchResult:
        path = Path(self.cfg.csv_dir)
        if not path.is_absolute():
            path = self.cfg.root / path
        file = path / f"{symbol}.csv"
        if not file.exists():
            raise ProviderError(f"csv: {file} not found")
        bars = [b for b in parse_csv_text(file.read_text(), symbol)
                if start <= b.open_time <= end]
        if not bars:
            raise ProviderError(f"csv: no bars for {symbol} in range")
        return FetchResult(
            bars=bars, source="csv (MT5 collector export)",
            source_symbol=symbol,
            price_basis="broker feed as exported (mid assumed)")

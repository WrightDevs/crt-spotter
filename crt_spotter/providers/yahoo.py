"""Yahoo Finance chart endpoint (free, no key).

Limitations, labelled wherever its data is used:
- Indicative prices, no bid/ask, so no observed spread (config assumed
  spread is used for the sweep threshold).
- 15m history only reaches back ~60 trading days; older segments fall
  back to 60m bars (daily/weekly OHLC extremes are unaffected in
  practice, sweep-session timing is coarser there).
- Spot XAUUSD/XAGUSD are not available; GC=F / SI=F continuous futures
  are used as clearly-labelled proxies.
- Unofficial endpoint; check Yahoo's terms for your use.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..models import Bar
from .base import FetchResult, Provider, ProviderError

SYMBOL_MAP = {"XAUUSD": "GC=F", "XAGUSD": "SI=F", "BTCUSD": "BTC-USD"}


def yahoo_symbol(symbol: str) -> str:
    return SYMBOL_MAP.get(symbol, symbol + "=X")


def parse_chart(payload: dict, symbol: str, source_symbol: str,
                interval_minutes: int) -> list[Bar]:
    try:
        result = payload["chart"]["result"][0]
        timestamps = result["timestamp"]
        quote = result["indicators"]["quote"][0]
    except (KeyError, IndexError, TypeError):
        raise ProviderError(f"yahoo: unexpected payload for {symbol}")
    bars = []
    for i, ts in enumerate(timestamps):
        o, h, l, c = (quote["open"][i], quote["high"][i],
                      quote["low"][i], quote["close"][i])
        if None in (o, h, l, c):
            continue
        bars.append(Bar(
            symbol=symbol,
            open_time=datetime.fromtimestamp(ts, timezone.utc),
            open=o, high=h, low=l, close=c,
            spread=None, source_symbol=source_symbol,
            interval_minutes=interval_minutes))
    return bars


class YahooProvider(Provider):
    name = "yahoo"

    def _fetch(self, symbol, src, start, end, interval, minutes):
        url = (f"https://query2.finance.yahoo.com/v8/finance/chart/{src}"
               f"?interval={interval}&period1={int(start.timestamp())}"
               f"&period2={int(end.timestamp())}")
        return parse_chart(self.http_json(url), symbol, src, minutes)

    def fetch_bars(self, symbol: str, start: datetime,
                   end: datetime) -> FetchResult:
        src = yahoo_symbol(symbol)
        notes = []
        if src != symbol + "=X":
            notes.append(f"{symbol} spot unavailable on Yahoo; using {src} "
                         "continuous futures as proxy")
        bars: dict[datetime, Bar] = {}
        # 15m in <=50-day chunks; Yahoo rejects older 15m windows (422),
        # so walk backwards and stop at the first rejection.
        chunk_end = end
        oldest_15m = None
        while chunk_end > start:
            chunk_start = max(start, chunk_end - timedelta(days=50))
            try:
                got = self._fetch(symbol, src, chunk_start, chunk_end,
                                  "15m", 15)
            except ProviderError:
                break
            if not got:
                break
            for b in got:
                bars[b.open_time] = b
            oldest_15m = min(b.open_time for b in got)
            if chunk_start == start:
                break
            chunk_end = chunk_start
        # Backfill anything before the 15m window with 60m bars.
        backfill_end = oldest_15m or end
        if start < backfill_end:
            try:
                got = self._fetch(symbol, src, start, backfill_end,
                                  "60m", 60)
                added = 0
                for b in got:
                    if b.open_time not in bars:
                        bars[b.open_time] = b
                        added += 1
                if added:
                    notes.append(
                        f"60m bars used before {backfill_end.date()} "
                        "(Yahoo 15m history limit)")
            except ProviderError as e:
                notes.append(f"60m backfill failed: {e}")
        result = [bars[k] for k in sorted(bars)
                  if start <= k < end + timedelta(days=1)]
        if not result:
            raise ProviderError(f"yahoo: no bars for {symbol}")
        return FetchResult(
            bars=result, source="yahoo", source_symbol=src,
            price_basis="indicative (no bid/ask; assumed spread from config)",
            notes=notes)

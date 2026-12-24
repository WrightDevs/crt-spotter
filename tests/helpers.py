from datetime import datetime, timedelta, timezone

from crt_spotter.config import Config
from crt_spotter.models import Bar, Candle

UTC = timezone.utc


def cfg(**overrides):
    c = Config()
    c.tick_size = {"EURUSD": 0.00001}
    c.assumed_spread = {"EURUSD": 0.00010}
    for k, v in overrides.items():
        setattr(c, k, v)
    return c


def candle(day_offset, o, h, l, c, timeframe="daily", symbol="EURUSD"):
    open_t = datetime(2026, 1, 5, 22, tzinfo=UTC) + timedelta(days=day_offset)
    span = timedelta(days=1 if timeframe == "daily" else 7)
    return Candle(symbol=symbol, timeframe=timeframe, open_time=open_t,
                  close_time=open_t + span, open=o, high=h, low=l, close=c)


def bar(t, o, h, l, c, symbol="EURUSD", minutes=15):
    return Bar(symbol=symbol, open_time=t, open=o, high=h, low=l, close=c,
               interval_minutes=minutes)

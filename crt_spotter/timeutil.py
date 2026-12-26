"""Candle anchoring: day closes 17:00 America/New_York, week runs
Sunday 17:00 to Friday 17:00 New York. All storage UTC; DST handled by
the IANA timezone database via zoneinfo.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
WAT = ZoneInfo("Africa/Lagos")
UTC = timezone.utc
CLOSE_TIME = time(17, 0)


def _ny_open_for(local_date) -> datetime:
    """17:00 New York on a local date, as UTC."""
    return datetime.combine(local_date, CLOSE_TIME, tzinfo=NY).astimezone(UTC)


def daily_bucket(t: datetime):
    """Return (open_utc, close_utc) of the Daily candle containing t,
    or None if t is in the weekend gap (Fri 17:00 NY to Sun 17:00 NY).

    Sunday 17:00 NY opens Monday's candle; it closes Monday 17:00 NY.
    A bar exactly at 17:00 NY belongs to the next candle.
    """
    local = t.astimezone(NY)
    open_utc = _ny_open_for(local.date())
    if t < open_utc:
        open_utc = _ny_open_for(local.date() - timedelta(days=1))
    open_local = open_utc.astimezone(NY)
    # Weekend gap: opens Friday 17:00 or Saturday 17:00 have no candle.
    if open_local.weekday() in (4, 5):  # Fri, Sat
        return None
    # Close is the next 17:00 NY that is not Saturday/Sunday.
    close_date = open_local.date() + timedelta(days=1)
    while close_date.weekday() in (5, 6):  # Sat, Sun -> Monday
        close_date += timedelta(days=1)
    # Sunday open closes Monday (handled: Sun+1=Mon). Thu open closes Fri.
    return open_utc, _ny_open_for(close_date)


def weekly_bucket(t: datetime):
    """Return (open_utc, close_utc) of the Weekly candle containing t
    (Sunday 17:00 NY to Friday 17:00 NY), or None in the weekend gap."""
    daily = daily_bucket(t)
    if daily is None:
        return None
    local = t.astimezone(NY)
    # Find the Sunday 17:00 NY at or before t.
    days_since_sunday = (local.weekday() + 1) % 7  # Mon=0..Sun=6 -> Sun=0
    sunday = local.date() - timedelta(days=days_since_sunday)
    open_utc = _ny_open_for(sunday)
    if t < open_utc:  # e.g. Sunday afternoon before 17:00 (gap, caught above)
        open_utc = _ny_open_for(sunday - timedelta(days=7))
    friday = open_utc.astimezone(NY).date() + timedelta(days=5)
    return open_utc, _ny_open_for(friday)


def bucket(t: datetime, timeframe: str):
    return daily_bucket(t) if timeframe == "daily" else weekly_bucket(t)


def market_open(t: datetime, symbol: str | None = None) -> bool:
    """FX market open Sunday 17:00 NY through Friday 17:00 NY.

    Closed all day on 25 Dec and 1 Jan (NY dates), and from 17:00 NY
    on 24/31 Dec. Metals (XAUUSD, XAGUSD) close early on 24 Dec at
    13:45 NY.
    """
    if symbol == "BTCUSD":
        return True  # crypto trades 24/7
    local = t.astimezone(NY)
    md = (local.month, local.day)

    # Full-day holiday closures
    if md in ((12, 25), (1, 1)):
        return False

    # Christmas Eve / New Year's Eve early close
    if md == (12, 24):
        if symbol in ("XAUUSD", "XAGUSD"):
            if local.hour > 13 or (local.hour == 13 and local.minute >= 45):
                return False
        if local.hour >= 17:
            return False

    if md == (12, 31) and local.hour >= 17:
        return False

    return daily_bucket(t) is not None


def session_tag(t: datetime) -> str:
    """Session of a timestamp, by New York clock.

    Asia 17:00-02:00, London 02:00-07:00, New York 07:00-17:00 (NY time).
    """
    hour = t.astimezone(NY).hour
    if 2 <= hour < 7:
        return "London"
    if 7 <= hour < 17:
        return "New York"
    return "Asia"


def fmt_both(t: datetime) -> str:
    wat = t.astimezone(WAT).strftime("%a %Y-%m-%d %H:%M WAT")
    ny = t.astimezone(NY).strftime("%a %Y-%m-%d %H:%M NY")
    return f"{wat} / {ny}"

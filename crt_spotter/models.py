from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class Bar:
    """One intraday OHLC bar. open_time is timezone-aware UTC."""

    symbol: str
    open_time: datetime
    open: float
    high: float
    low: float
    close: float
    spread: Optional[float] = None  # ask-bid at bar close, if provider gives it
    source_symbol: str = ""  # e.g. GC=F when symbol is XAUUSD (proxy)
    interval_minutes: int = 15


@dataclass
class Candle:
    """Aggregated Daily or Weekly candle, anchored 17:00 America/New_York."""

    symbol: str
    timeframe: str  # "daily" | "weekly"
    open_time: datetime  # UTC
    close_time: datetime  # UTC
    open: float
    high: float
    low: float
    close: float
    bars: list = field(default_factory=list)  # intraday Bars inside, chronological
    coverage: float = 1.0  # fraction of expected intraday bars present
    spread: Optional[float] = None  # last known spread inside the candle

    @property
    def eq(self) -> float:
        return (self.high + self.low) / 2.0

    @property
    def range_size(self) -> float:
        return self.high - self.low


@dataclass
class Setup:
    symbol: str
    timeframe: str
    direction: str  # "bullish" (CRL swept) | "bearish" (CRH swept)
    c1_open: datetime
    c1_close: datetime
    crh: float
    crl: float
    eq: float
    c2_open: datetime
    c2_close_time: datetime
    c2_close: float
    sweep_extreme: float
    sweep_depth: float
    sweep_depth_pct: float  # % of C1 range
    sweep_time: Optional[datetime] = None  # intraday bar that made the extreme
    inside_candles: int = 0
    spread_at_sweep: Optional[float] = None
    threshold: float = 0.0
    c3_open: Optional[datetime] = None
    c3_close_time: Optional[datetime] = None
    price_vs_eq: str = ""  # filled at alert time
    tags: dict = field(default_factory=dict)
    source: str = ""
    source_symbol: str = ""
    data_status: str = "live"
    invalidated: bool = False  # set True if C3 re-swept the swept side
    status: str = "live"  # "live" | "invalidated" | "historical"

    @property
    def setup_key(self) -> str:
        return (
            f"{self.symbol}:{self.timeframe}:{self.direction}:"
            f"{self.c1_open.isoformat()}:{self.c2_open.isoformat()}"
        )


@dataclass
class HeadsUp:
    symbol: str
    timeframe: str
    direction: str
    c1_open: datetime
    crh: float
    crl: float
    eq: float
    sweep_extreme: float
    sweep_time: Optional[datetime] = None
    source: str = ""
    source_symbol: str = ""

    @property
    def dedup_key(self) -> str:
        return (
            f"headsup:{self.symbol}:{self.timeframe}:{self.direction}:"
            f"{self.c1_open.isoformat()}"
        )


@dataclass
class User:
    """A Telegram chat/user entitled to receive CRT Spotter alerts."""
    telegram_chat_id: str  # PK - the chat id as string
    username: str | None = None
    first_name: str | None = None
    plan: str = "free"
    status: str = "active"  # active | stopped | blocked
    created_at: str = ""    # ISO timestamp
    last_seen_at: str = ""  # ISO timestamp

    def __post_init__(self):
        if not self.created_at:
            from datetime import datetime, timezone
            self.created_at = datetime.now(timezone.utc).isoformat()

    @property
    def is_active(self) -> bool:
        return self.status == "active"

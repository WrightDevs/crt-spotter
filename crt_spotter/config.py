from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PAIRS = [
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD", "USDCAD",
    "USDCHF", "EURJPY", "GBPJPY", "EURGBP", "XAUUSD", "XAGUSD",
]


@dataclass
class Config:
    pairs: list = field(default_factory=lambda: list(DEFAULT_PAIRS))
    provider: str = "yahoo"
    provider_chain: list = field(
        default_factory=lambda: ["twelvedata", "yahoo"])
    heads_up_enabled: bool = True
    max_inside_candles: int = 5
    stale_minutes: int = 45
    lookback_days: int = 400
    chart_enabled: bool = True
    # -- Multi-user / entitlement config ---------------------------------
    multi_user_enabled: bool = True
    default_plan: str = "free"
    plans: dict = field(default_factory=dict)
    # -- Twelve Data credit management -----------------------------------
    max_api_credits_per_day: int = 750   # under the 800/day free cap
    api_pace_seconds: float = 8.0        # min seconds between API calls
    api_batch_size: int = 6              # pairs per batch before pause
    api_batch_pause_seconds: float = 65.0  # pause between batches
    incremental_window_days: int = 3     # recent window for incremental fetch
    api_sleep_enabled: bool = True       # set False in tests (no real sleep)
    prior_level_lookback: dict = field(
        default_factory=lambda: {"daily": 20, "weekly": 12})
    fvg_lookback: dict = field(
        default_factory=lambda: {"daily": 12, "weekly": 12})
    tick_size: dict = field(default_factory=dict)
    assumed_spread: dict = field(default_factory=dict)
    database: str = "data/crt_spotter.db"
    csv_dir: str = "data/csv"
    root: Path = field(default_factory=lambda: Path("."))
    owner_chat_id: str | None = None
    bot_username: str | None = None

    def tick(self, symbol: str) -> float:
        if symbol in self.tick_size:
            return float(self.tick_size[symbol])
        if symbol.endswith("JPY"):
            return 0.001
        if symbol == "XAUUSD":
            return 0.01
        if symbol == "XAGUSD":
            return 0.001
        return 0.00001

    def spread_floor(self, symbol: str, observed: float | None) -> float:
        """Sweep threshold: max(2 ticks, current spread).

        Uses the observed spread when the provider supplies bid/ask,
        otherwise the configured assumed spread for the pair.
        """
        spread = observed if observed else float(
            self.assumed_spread.get(symbol, 0.0))
        return max(2 * self.tick(symbol), spread)

    @property
    def db_path(self) -> Path:
        p = Path(self.database)
        return p if p.is_absolute() else self.root / p


def load_config(path: str | Path | None = None) -> Config:
    if path is None:
        env = os.environ.get("CRT_SPOTTER_CONFIG")
        path = Path(env) if env else Path(__file__).resolve().parent.parent / "config.json"
    path = Path(path)
    cfg = Config(root=path.resolve().parent)
    data = {}
    if path.exists():
        data = json.loads(path.read_text())
        for key, value in data.items():
            if hasattr(cfg, key):
                setattr(cfg, key, value)
    # Backwards compatibility: if only provider (string) is set but not
    # provider_chain, wrap it as a single-element chain.
    if "provider_chain" not in data:
        cfg.provider_chain = [cfg.provider]
    if os.environ.get("CRT_SPOTTER_PROVIDER"):
        cfg.provider = os.environ["CRT_SPOTTER_PROVIDER"]
        cfg.provider_chain = [cfg.provider]
    if os.environ.get("CRT_SPOTTER_PROVIDER_CHAIN"):
        cfg.provider_chain = [
            p.strip() for p in os.environ["CRT_SPOTTER_PROVIDER_CHAIN"].split(",")
        ]
    if os.environ.get("CRT_SPOTTER_DATABASE"):
        cfg.database = os.environ["CRT_SPOTTER_DATABASE"]
    if os.environ.get("CRT_SPOTTER_OWNER_CHAT_ID"):
        cfg.owner_chat_id = os.environ["CRT_SPOTTER_OWNER_CHAT_ID"]
    if os.environ.get("CRT_SPOTTER_BOT_USERNAME"):
        cfg.bot_username = os.environ["CRT_SPOTTER_BOT_USERNAME"]
    return cfg


def load_dotenv(root: Path) -> None:
    """Minimal .env loader (KEY=VALUE lines). Existing env wins."""
    env_file = root / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

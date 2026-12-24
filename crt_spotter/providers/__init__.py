from __future__ import annotations

from ..config import Config
from .base import Provider, ProviderError
from .csvfile import CsvProvider
from .dukascopy import DukascopyProvider
from .massive import MassiveProvider
from .twelvedata import TwelveDataProvider
from .yahoo import YahooProvider

PROVIDERS = {
    "yahoo": YahooProvider,
    "twelvedata": TwelveDataProvider,
    "massive": MassiveProvider,
    "dukascopy": DukascopyProvider,
    "csv": CsvProvider,
}


def get_provider(name: str, cfg: Config) -> Provider:
    try:
        return PROVIDERS[name.lower()](cfg)
    except KeyError:
        raise ProviderError(
            f"Unknown provider {name!r}; choose from {sorted(PROVIDERS)}")


__all__ = ["Provider", "ProviderError", "get_provider", "PROVIDERS"]

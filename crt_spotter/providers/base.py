from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime

from ..config import Config
from ..models import Bar


class ProviderError(RuntimeError):
    pass


@dataclass
class FetchResult:
    bars: list
    source: str
    source_symbol: str
    price_basis: str  # e.g. "mid (bid/ask)", "indicative, no spread"
    notes: list = field(default_factory=list)
    api_calls: int = 1  # number of HTTP API calls made to fetch these bars


class Provider:
    name = "base"

    def __init__(self, cfg: Config):
        self.cfg = cfg

    def fetch_bars(self, symbol: str, start: datetime,
                   end: datetime) -> FetchResult:
        raise NotImplementedError

    # -- shared HTTP helper with polite retry/backoff -------------------
    def http_get(self, url: str, headers: dict | None = None,
                 retries: int = 3, timeout: int = 30) -> bytes:
        last = None
        for attempt in range(retries):
            try:
                req = urllib.request.Request(
                    url, headers={"User-Agent": "crt-spotter/1.0",
                                  **(headers or {})})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.read()
            except urllib.error.HTTPError as e:
                last = e
                if e.code in (401, 403, 404, 422):
                    raise ProviderError(f"{self.name}: HTTP {e.code} for request")
                time.sleep(2 ** attempt * 2)
            except Exception as e:  # timeouts, disconnects
                last = e
                time.sleep(2 ** attempt * 2)
        raise ProviderError(f"{self.name}: request failed: {last}")

    def http_json(self, url: str, headers: dict | None = None):
        return json.loads(self.http_get(url, headers))

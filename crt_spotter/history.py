from __future__ import annotations

import csv
import io
from collections import Counter
from datetime import datetime, timedelta, timezone

from .config import Config
from .providers import ProviderError, get_provider
from .scanner import analyse_symbol
from .timeutil import NY, WAT

CSV_FIELDS = [
    "symbol", "source_symbol", "timeframe", "direction",
    "c1_open_utc", "c2_open_utc", "c2_close_utc", "c3_open_utc",
    "crh", "crl", "eq", "sweep_extreme", "sweep_depth_pct",
    "c2_close", "inside_candles", "sweep_session",
    "prior_level_tag", "htf_fvg_tag", "weekly_agreement_tag",
    "source",
]


def run_history(cfg: Config, months: int = 3,
                end: datetime | None = None,
                provider_name: str | None = None,
                symbols: list | None = None):
    """Historical scan. Setups are those whose C2 closed inside the
    window [end - months, end]. Extra lookback is fetched so C1 and
    tags at the window edge are correct."""
    end = end or datetime.now(timezone.utc)
    window_start = end - timedelta(days=round(months * 30.44))
    fetch_start = window_start - timedelta(days=400)
    provider = get_provider(provider_name or cfg.provider, cfg)

    all_setups, coverage = [], {}
    for symbol in (symbols or cfg.pairs):
        try:
            result = provider.fetch_bars(symbol, fetch_start, end)
        except ProviderError as e:
            coverage[symbol] = {"error": str(e)}
            continue
        setups, _hu, info = analyse_symbol(
            symbol, result.bars, cfg, end,
            source=result.source, source_symbol=result.source_symbol)
        in_window = [s for s in setups
                     if window_start <= s.c2_close_time <= end]
        all_setups.extend(in_window)
        coverage[symbol] = {
            **info, "source": result.source,
            "source_symbol": result.source_symbol,
            "price_basis": result.price_basis,
            "notes": result.notes,
            "setups": len(in_window),
        }
    all_setups.sort(key=lambda s: (s.c2_close_time, s.symbol))
    return all_setups, coverage, window_start, end


def setups_to_csv(setups) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_FIELDS)
    writer.writeheader()
    for s in setups:
        writer.writerow({
            "symbol": s.symbol, "source_symbol": s.source_symbol,
            "timeframe": s.timeframe, "direction": s.direction,
            "c1_open_utc": s.c1_open.isoformat(),
            "c2_open_utc": s.c2_open.isoformat(),
            "c2_close_utc": s.c2_close_time.isoformat(),
            "c3_open_utc": s.c3_open.isoformat() if s.c3_open else "",
            "crh": s.crh, "crl": s.crl, "eq": round(s.eq, 6),
            "sweep_extreme": s.sweep_extreme,
            "sweep_depth_pct": round(s.sweep_depth_pct, 2),
            "c2_close": s.c2_close, "inside_candles": s.inside_candles,
            "sweep_session": s.tags.get("sweep_session", ""),
            "prior_level_tag": s.tags.get("prior_level", ""),
            "htf_fvg_tag": s.tags.get("htf_fvg", ""),
            "weekly_agreement_tag": s.tags.get("weekly_agreement", ""),
            "source": s.source,
        })
    return buf.getvalue()


def _d(t: datetime) -> str:
    return t.astimezone(NY).strftime("%Y-%m-%d")


def setups_to_markdown(setups, coverage, window_start, end,
                       provider_name: str) -> str:
    counts = Counter((s.symbol, s.timeframe) for s in setups)
    lines = [
        "# CRT Spotter — historical setup list",
        "",
        f"Window: C2 closed between {window_start.date()} and {end.date()} "
        f"(UTC). Provider: {provider_name}. Candles anchored 17:00 "
        "America/New_York (day) and Sunday 17:00–Friday 17:00 NY (week), "
        "built from intraday bars. Dates below are New York candle dates "
        "(alert fires at C2 close; C3 is the next candle — Monday after a Friday C2, next week after a weekly C2).",
        "",
        "Spotter only: these are pattern detections for chart comparison, "
        "not entry signals or advice.",
        "",
        f"**Total setups: {len(setups)}** "
        f"({sum(1 for s in setups if s.timeframe == 'weekly')} weekly, "
        f"{sum(1 for s in setups if s.timeframe == 'daily')} daily)",
        "",
        "## Coverage by pair",
        "",
        "| Pair | Source symbol | Bars | First bar (UTC) | Last bar (UTC) | "
        "Daily candles | Weekly candles | Setups (W/D) | Notes |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for symbol, cov in coverage.items():
        if "error" in cov:
            lines.append(f"| {symbol} | — | 0 | — | — | — | — | 0 | "
                         f"ERROR: {cov['error']} |")
            continue
        notes = "; ".join(cov.get("notes", []))
        if cov.get("daily_low_coverage"):
            notes += f" {cov['daily_low_coverage']} low-coverage daily candles excluded."
        lines.append(
            f"| {symbol} | {cov['source_symbol']} | {cov['bar_count']} | "
            f"{cov['first_bar'].date() if cov['first_bar'] else '—'} | "
            f"{cov['last_bar'].date() if cov['last_bar'] else '—'} | "
            f"{cov['daily_candles']} | {cov['weekly_candles']} | "
            f"{counts.get((symbol, 'weekly'), 0)}/"
            f"{counts.get((symbol, 'daily'), 0)} | {notes} |")
    lines += ["", "## Every setup", "",
              "| C2 close / alert (NY) | Pair | TF | Dir | CRH | CRL | EQ | "
              "Sweep extreme | Depth % | C2 close | Session | Tags |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in setups:
        tags = (f"prior: {s.tags.get('prior_level','?')}; "
                f"FVG: {s.tags.get('htf_fvg','?')}; "
                f"{s.tags.get('weekly_agreement','?')}")
        lines.append(
            f"| {_d(s.c2_close_time)} | {s.symbol} | {s.timeframe} | "
            f"{s.direction} | {s.crh:g} | {s.crl:g} | {s.eq:.5g} | "
            f"{s.sweep_extreme:g} | {s.sweep_depth_pct:.1f} | "
            f"{s.c2_close:g} | {s.tags.get('sweep_session','?')} | {tags} |")
    lines += [
        "",
        "## How to compare against your charts",
        "",
        "Set your chart timezone to New York (UTC-5/-4) or use a broker "
        "server on GMT+2/+3 so daily candles close 17:00 NY. For each row, "
        "check the C1 candle before the C3-open date: C2 should have swept "
        "one side of C1 and closed back inside. Small price differences vs "
        "your broker are expected (different feed); the pattern dates "
        "should match.",
        "",
        f"Generated {datetime.now(timezone.utc).isoformat()} "
        f"({datetime.now(WAT).strftime('%Y-%m-%d %H:%M WAT')}).",
    ]
    return "\n".join(lines) + "\n"

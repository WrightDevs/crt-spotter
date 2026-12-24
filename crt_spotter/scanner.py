from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .aggregate import aggregate, aggregate_monthly, closed_candles
from .alerts import (TelegramSender, flush_outbox, format_heads_up,
                     format_setup_alert)
from .chart import render_chart
from .config import Config
from .db import Database
from .engine import check_heads_up, current_c1, scan_candles
from .models import Setup
from .providers import ProviderError, get_provider
from .tags import apply_tags
from .timeutil import bucket, market_open


def analyse_symbol(symbol: str, bars, cfg: Config, now: datetime,
                   source: str = "", source_symbol: str = ""):
    """Return (setups, heads_ups, coverage_info, daily_all, weekly_all).

    daily_all / weekly_all include forming candles (all buckets with bars)
    so the chart renderer can locate the forming C3 / C2.
    """
    daily_all = aggregate(bars, "daily")
    weekly_all = aggregate(bars, "weekly")
    daily = closed_candles(daily_all, now)
    weekly = closed_candles(weekly_all, now)

    weekly_setups = scan_candles(weekly, cfg)
    daily_setups = scan_candles(daily, cfg)

    def last_weekly_before(t, exclude=None):
        prior = [s for s in weekly_setups
                 if s.c2_close_time <= t and s is not exclude]
        return prior[-1] if prior else None

    for s in weekly_setups:
        apply_tags(s, same_tf_history=weekly,
                   htf_candles=aggregate_monthly(daily),
                   last_weekly=last_weekly_before(s.c1_open, exclude=s),
                   cfg=cfg)
    for s in daily_setups:
        apply_tags(s, same_tf_history=daily, htf_candles=weekly,
                   last_weekly=last_weekly_before(s.c2_close_time), cfg=cfg)
    setups = sorted(weekly_setups + daily_setups,
                    key=lambda s: s.c2_close_time)
    for s in setups:
        s.source = source
        s.source_symbol = source_symbol

    heads_ups = []  # list of (HeadsUp, forming_candle)
    if cfg.heads_up_enabled:
        for candles_all, candles_closed in ((daily_all, daily),
                                            (weekly_all, weekly)):
            c1, _ = current_c1(candles_closed, cfg)
            if c1 is None:
                continue
            forming = [c for c in candles_all
                       if c.open_time > c1.open_time and c.close_time > now]
            # The forming candle must be the immediate next bucket after
            # the last closed candle (inside candles keep the same C1).
            if not forming:
                continue
            hu = check_heads_up(c1, forming[0], cfg)
            if hu:
                hu.source = source
                hu.source_symbol = source_symbol
                heads_ups.append((hu, forming[0]))

    info = {
        "daily_candles": len(daily), "weekly_candles": len(weekly),
        "daily_low_coverage": sum(
            1 for c in daily_all if c.close_time <= now and c.coverage < 0.30),
        "weekly_low_coverage": sum(
            1 for c in weekly_all if c.close_time <= now and c.coverage < 0.30),
        "last_bar": max((b.open_time for b in bars), default=None),
        "first_bar": min((b.open_time for b in bars), default=None),
        "bar_count": len(bars),
    }
    return setups, heads_ups, info, daily_all, weekly_all


def _render_setup_chart(s: Setup, candles_all: list, cfg: Config,
                        now: datetime) -> bytes | None:
    """Render a chart PNG for a setup. Returns None on any failure."""
    # C3 forming: first candle after C2's close.
    forming = None
    for c in candles_all:
        if c.open_time > s.c2_close_time:
            forming = c
            break
    try:
        return render_chart(candles_all, s, cfg, forming=forming)
    except Exception:  # noqa: BLE001 — chart must never block an alert
        return None


def _render_heads_up_chart(hu, forming, candles_all: list,
                           cfg: Config) -> bytes | None:
    """Render a chart PNG for a heads-up. Returns None on any failure."""
    try:
        return render_chart(candles_all, hu, cfg, forming=forming)
    except Exception:  # noqa: BLE001 — chart must never block an alert
        return None


def scan_once(cfg: Config, db: Database, provider_name: str | None = None,
              dry_run: bool = False, now: datetime | None = None,
              symbols: list | None = None, alert: bool = True) -> dict:
    """One live scan: fetch, detect, save, queue alerts, flush outbox."""
    now = now or datetime.now(timezone.utc)
    provider = get_provider(provider_name or cfg.provider, cfg)
    start = now - timedelta(days=cfg.lookback_days)
    summary = {"symbols": {}, "new_setups": 0, "heads_ups": 0,
               "stale": [], "errors": {}}

    for symbol in (symbols or cfg.pairs):
        try:
            result = provider.fetch_bars(symbol, start, now)
        except ProviderError as e:
            summary["errors"][symbol] = str(e)
            continue
        (setups, heads_ups, info,
         daily_all, weekly_all) = analyse_symbol(
            symbol, result.bars, cfg, now,
            source=result.source, source_symbol=result.source_symbol)
        summary["symbols"][symbol] = info

        # Stale-data check (only while market is open).
        last_bar = info["last_bar"]
        stale = (market_open(now, symbol) and last_bar is not None and
                 now - last_bar > timedelta(minutes=cfg.stale_minutes))
        if stale:
            summary["stale"].append(symbol)
            if alert:
                key = f"stale:{symbol}:{now.date()}:{now.hour}"
                db.enqueue_alert(
                    key, "stale",
                    f"CRT SPOTTER DATA STALE — {symbol}: last bar "
                    f"{last_bar.isoformat()} ({result.source}). "
                    "No prices have been filled in.")

        latest_price = result.bars[-1].close if result.bars else None
        for s in setups:
            s.data_status = "stale" if stale else "live"
            is_new = db.save_setup(s)
            # Only alert setups whose C3 has just started (C2 closed
            # within the last day for daily / week for weekly), so a
            # first run does not spam historical setups.
            fresh_window = timedelta(days=1 if s.timeframe == "daily" else 7)
            if alert and now - s.c2_close_time <= fresh_window:
                candles_all = daily_all if s.timeframe == "daily" else weekly_all
                chart_bytes = None
                if cfg.chart_enabled:
                    chart_bytes = _render_setup_chart(s, candles_all, cfg, now)
                if db.enqueue_alert(
                        f"setup:{s.setup_key}", "setup",
                        format_setup_alert(s, latest_price),
                        chart_blob=chart_bytes):
                    summary["new_setups"] += 1
            elif is_new:
                summary["new_setups"] += 0  # saved silently (historical)
        if alert:
            for hu, forming in heads_ups:
                candles_all = daily_all if hu.timeframe == "daily" else weekly_all
                chart_bytes = None
                if cfg.chart_enabled:
                    chart_bytes = _render_heads_up_chart(
                        hu, forming, candles_all, cfg)
                if db.enqueue_alert(
                        hu.dedup_key, "heads_up",
                        format_heads_up(hu),
                        chart_blob=chart_bytes):
                    summary["heads_ups"] += 1

    if alert:
        summary["outbox"] = flush_outbox(db, TelegramSender(dry_run=dry_run))
    return summary

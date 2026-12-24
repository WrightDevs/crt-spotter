from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from .aggregate import aggregate, aggregate_monthly, closed_candles
from .alerts import (TelegramSender, flush_outbox, format_heads_up,
                     format_invalidation, format_fallback_notice,
                     format_recovery_notice, format_setup_alert)
from .chart import render_chart
from .config import Config
from .db import Database
from .engine import check_heads_up, current_c1, scan_candles
from .models import Setup
from .providers import ProviderError, get_provider
from .tags import apply_tags
from .timeutil import bucket, market_open


def _pace(last_call: list, cfg: Config) -> None:
    """Enforce minimum seconds between API calls (no-op in tests)."""
    if not cfg.api_sleep_enabled:
        last_call[0] = time.time()
        return
    now_ts = time.time()
    elapsed = now_ts - last_call[0]
    if elapsed < cfg.api_pace_seconds:
        time.sleep(cfg.api_pace_seconds - elapsed)
    last_call[0] = time.time()


def _batch_pause(batch_index: int, batch_size: int, cfg: Config,
                 last_call: list) -> None:
    """Pause between batches of symbol fetches to stay under 8 calls/min."""
    if not cfg.api_sleep_enabled:
        return
    if batch_index > 0 and batch_index % cfg.api_batch_size == 0:
        time.sleep(cfg.api_batch_pause_seconds)


def _provider_cooldown_seconds(reason: str, failure_count: int,
                               cfg: Config) -> int:
    """Return cooldown seconds based on failure type and count."""
    reason_l = reason.lower()
    if "rate" in reason_l or "429" in reason_l:
        base = 70  # minute-limit cooldown
    elif "budget" in reason_l or "daily" in reason_l:
        # Until UTC midnight
        now_utc = datetime.now(timezone.utc)
        tomorrow = (now_utc + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0)
        return int((tomorrow - now_utc).total_seconds())
    else:
        base = 600  # 10 minutes for other errors
    # Exponential backoff, capped at 1 hour
    return min(base * (2 ** (failure_count - 1)), 3600)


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


def _candles_since_c2(candles_all: list, c2_close_time: datetime,
                      now: datetime) -> list:
    """Return closed candles whose open_time >= c2_close_time and
    close_time <= now (candles since C2 closed, up to now)."""
    result = []
    for c in candles_all:
        if c.open_time >= c2_close_time and c.close_time <= now:
            result.append(c)
    return result


def _is_invalidated(s: Setup, candles_since_c2: list, cfg: Config):
    """Check if C3 re-swept the swept side beyond the threshold.

    Returns (invalidated: bool, extreme_price: float | None).
    Bearish: any bar high > CRH + threshold invalidates.
    Bullish: any bar low < CRL - threshold invalidates.
    Uses the same threshold as sweep detection (max(2 ticks, spread)).
    """
    threshold = cfg.spread_floor(s.symbol, None)
    if s.direction == "bearish":
        for c in candles_since_c2:
            if c.high > s.crh + threshold:
                return True, c.high
    else:  # bullish
        for c in candles_since_c2:
            if c.low < s.crl - threshold:
                return True, c.low
    return False, None


def _bars_usable(bars: list, symbol: str, cfg: Config,
                 now: datetime) -> bool:
    """Return True if bars are usable: last bar not stale while market open."""
    if not bars:
        return False
    last_bar = bars[-1].open_time
    stale = (market_open(now, symbol) and
             now - last_bar > timedelta(minutes=cfg.stale_minutes))
    return not stale


def _render_setup_chart(s: Setup, candles_all: list, cfg: Config,
                        now: datetime) -> bytes | None:
    """Render a chart PNG for a setup. Returns None on any failure."""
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


def _fetch_symbol_bars(symbol: str, cfg: Config, db: Database,
                       provider_name: str, now: datetime,
                       last_call: list) -> tuple[list, str, str] | None:
    """Fetch bars for one symbol from a specific provider.

    Returns (bars, source, source_symbol) or None on failure.
    Handles pacing, credit budget, and circuit recording.
    """
    today = now.strftime("%Y-%m-%d")

    # --- Credit budget guard -------------------------------------------
    credits_used = db.get_api_credits(today)
    if credits_used >= cfg.max_api_credits_per_day:
        reason = f"daily credit budget {cfg.max_api_credits_per_day} reached"
        db.record_failure(provider_name, reason,
                          _provider_cooldown_seconds(reason, 1, cfg), now)
        print(f"[credit budget] {provider_name}: {reason}, circuit opened")
        return None

    lookback_start = now - timedelta(days=cfg.lookback_days)
    cached_min, cached_max = db.get_cached_extent(symbol)

    # --- Backfill (first run or cache gap) -----------------------------
    if cached_min is None or cached_min > lookback_start:
        fetch_start = lookback_start
        if cached_max is not None:
            fetch_start = cached_max
        try:
            _pace(last_call, cfg)
            result = get_provider(provider_name, cfg).fetch_bars(
                symbol, fetch_start, now)
        except ProviderError as e:
            cooldown = _provider_cooldown_seconds(str(e), 1, cfg)
            db.record_failure(provider_name, str(e), cooldown, now)
            print(f"[provider fail] {provider_name}/{symbol}: {e}")
            return None
        db.save_bars(symbol, result.bars)
        db.record_api_credits(today, result.api_calls)
        all_bars = db.get_cached_bars(symbol, lookback_start, now)
        return all_bars, result.source, result.source_symbol

    # --- Incremental scan (steady state) -------------------------------
    fetch_start = now - timedelta(days=cfg.incremental_window_days)
    try:
        _pace(last_call, cfg)
        result = get_provider(provider_name, cfg).fetch_bars(
            symbol, fetch_start, now)
    except ProviderError as e:
        cooldown = _provider_cooldown_seconds(str(e), 1, cfg)
        db.record_failure(provider_name, str(e), cooldown, now)
        print(f"[provider fail] {provider_name}/{symbol}: {e}")
        return None
    db.save_bars(symbol, result.bars)
    db.record_api_credits(today, result.api_calls)
    all_bars = db.get_cached_bars(symbol, lookback_start, now)
    return all_bars, result.source, result.source_symbol


def _fetch_symbol_with_fallback(symbol: str, cfg: Config, db: Database,
                                now: datetime,
                                last_call: list) -> tuple[list, str, str, str] | None:
    """Try providers in chain order until one returns usable bars.

    Returns (bars, source, source_symbol, provider_used) or None if all
    providers fail. Tracks fallback/recovery state for notices.
    """
    provider_chain = list(cfg.provider_chain)
    primary = provider_chain[0]

    last_error = None
    for provider_name in provider_chain:
        # --- Circuit breaker check ----------------------------------
        if db.is_circuit_open(provider_name, now):
            print(f"[circuit open] {provider_name} for {symbol}, skipping")
            continue

        fetched = _fetch_symbol_bars(symbol, cfg, db, provider_name, now,
                                     last_call)
        if fetched is None:
            last_error = f"{provider_name} failed"
            continue

        bars, source, source_symbol = fetched

        # --- Usability check ----------------------------------------
        if not _bars_usable(bars, symbol, cfg, now):
            print(f"[bars stale] {provider_name}/{symbol}, trying next")
            continue

        # Success! Close circuit if it was open.
        db.close_circuit(provider_name, now)

        # Determine if we fell back from primary.
        provider_used = provider_name
        is_fallback = provider_used != primary
        return bars, source, source_symbol, provider_used, is_fallback

    # All providers failed.
    print(f"[all providers failed] {symbol}: {last_error}")
    return None


def _process_symbol(symbol: str, cfg: Config, db: Database, now: datetime,
                    last_call: list, alert: bool,
                    fallback_notice_sent: list,
                    recovery_notice_sent: list) -> dict:
    """Process one symbol through the provider chain.

    Returns a partial summary dict for this symbol.
    """
    summary = {"symbols": {}, "new_setups": 0, "heads_ups": 0,
               "invalidations": 0, "stale": [], "errors": {}}

    result = _fetch_symbol_with_fallback(symbol, cfg, db, now, last_call)
    if result is None:
        summary["errors"][symbol] = "all providers failed"
        return summary

    bars, source, source_symbol, provider_used, is_fallback = result

    # --- Fallback / recovery notices --------------------------------
    primary = cfg.provider_chain[0]
    if is_fallback and not fallback_notice_sent[0]:
        reason = f"{primary} unavailable (rate limit / outage / budget)"
        msg = format_fallback_notice(primary, provider_used, reason)
        key = f"fallback:{primary}:{provider_used}:{now.strftime('%Y-%m-%d')}"
        if db.enqueue_alert(key, "fallback", msg):
            fallback_notice_sent[0] = True
            print(f"[fallback notice] {primary} -> {provider_used}")
    elif not is_fallback and not recovery_notice_sent[0] and len(cfg.provider_chain) > 1:
        # Primary is working again; send recovery if we previously fell back.
        # Check if we had a fallback notice earlier today (simple heuristic:
        # if circuit was just closed for primary).
        msg = format_recovery_notice(primary)
        key = f"recovery:{primary}:{now.strftime('%Y-%m-%d')}"
        if db.enqueue_alert(key, "recovery", msg):
            recovery_notice_sent[0] = True
            print(f"[recovery notice] {primary} back online")

    (setups, heads_ups, info,
     daily_all, weekly_all) = analyse_symbol(
        symbol, bars, cfg, now,
        source=source, source_symbol=source_symbol)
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
                f"{last_bar.isoformat()} ({source}). "
                "No prices have been filled in.")

    latest_price = bars[-1].close if bars else None

    # --- Process newly-detected setups ---
    for s in setups:
        s.data_status = "stale" if stale else "live"
        is_new = db.save_setup(s)

        # Determine if C3 is currently forming or already closed.
        candles_all = daily_all if s.timeframe == "daily" else weekly_all
        candles_since = _candles_since_c2(candles_all, s.c2_close_time, now)

        # C3 already closed? -> historical/seed, no alert.
        c3_closed = any(
            c.open_time > s.c2_close_time and c.close_time <= now
            for c in candles_all)
        forming_now = any(
            c.open_time > s.c2_close_time and c.close_time > now
            for c in candles_all)

        if not forming_now and c3_closed:
            s.status = "historical"
            db.update_setup_status(s.setup_key, "historical",
                                   "seeded from historical replay")
            continue

        # C3 is forming: check invalidation before alerting.
        invalidated, extreme_price = _is_invalidated(
            s, candles_since, cfg)
        if invalidated:
            s.invalidated = True
            s.status = "invalidated"
            reason = (f"invalidated: C3 re-swept "
                      f"{'CRH' if s.direction == 'bearish' else 'CRL'}")
            db.update_setup_status(s.setup_key, "invalidated", reason)
            continue  # no live SETUP alert for invalidated setups

        # Valid setup with C3 forming: save as live and alert.
        s.status = "live"
        chart_bytes = None
        if cfg.chart_enabled:
            chart_bytes = _render_setup_chart(s, candles_all, cfg, now)
        if db.enqueue_alert(
                f"setup:{s.setup_key}", "setup",
                format_setup_alert(s, latest_price,
                                   is_fallback=is_fallback),
                chart_blob=chart_bytes):
            summary["new_setups"] += 1

    # --- Check previously-alerted setups for invalidation follow-up ---
    if alert:
        live_setups = db.get_live_setups()
        for row in live_setups:
            if row["symbol"] != symbol:
                continue
            c3_close = row["c3_close_time"]
            if c3_close is not None:
                db.update_setup_status(row["setup_key"], "historical",
                                       "C3 closed")
                continue
            c2_close = datetime.fromisoformat(row["c2_close_time"])
            candles_all = (daily_all if row["timeframe"] == "daily"
                           else weekly_all)
            candles_since = _candles_since_c2(candles_all, c2_close, now)
            s_row = Setup(
                symbol=row["symbol"], timeframe=row["timeframe"],
                direction=row["direction"],
                c1_open=datetime.fromisoformat(row["c1_open"]),
                c1_close=datetime.fromisoformat(row["c2_close_time"]),
                crh=row["crh"], crl=row["crl"], eq=row["eq"],
                c2_open=datetime.fromisoformat(row["c2_open"]),
                c2_close_time=datetime.fromisoformat(
                    row["c2_close_time"]),
                c2_close=row["c2_close"],
                sweep_extreme=row["sweep_extreme"],
                sweep_depth=0.0, sweep_depth_pct=0.0,
                c3_open=datetime.fromisoformat(row["c3_open"])
                if row["c3_open"] else None,
                c3_close_time=None,
            )
            invalidated, extreme_price = _is_invalidated(
                s_row, candles_since, cfg)
            if invalidated:
                key = f"invalidation:{s_row.setup_key}"
                msg = format_invalidation(s_row, extreme_price)
                if db.enqueue_alert(key, "invalidation", msg):
                    db.update_setup_status(s_row.setup_key, "invalidated",
                                           "C3 re-swept swept side")
                    summary["invalidations"] += 1

    if alert:
        for hu, forming in heads_ups:
            candles_all = (daily_all if hu.timeframe == "daily"
                           else weekly_all)
            chart_bytes = None
            if cfg.chart_enabled:
                chart_bytes = _render_heads_up_chart(
                    hu, forming, candles_all, cfg)
            if db.enqueue_alert(
                    hu.dedup_key, "heads_up",
                    format_heads_up(hu),
                    chart_blob=chart_bytes):
                summary["heads_ups"] += 1

    return summary


def scan_once(cfg: Config, db: Database, provider_name: str | None = None,
              dry_run: bool = False, now: datetime | None = None,
              symbols: list | None = None, alert: bool = True) -> dict:
    """One live scan: fetch with provider failover, detect, save,
    queue alerts, flush outbox."""
    now = now or datetime.now(timezone.utc)

    # Resolve provider chain: backwards compat with single provider.
    if provider_name is not None:
        provider_chain = [provider_name]
    elif cfg.provider_chain:
        provider_chain = list(cfg.provider_chain)
    else:
        provider_chain = [cfg.provider]
    # Ensure config reflects the chain for _fetch_symbol_with_fallback.
    cfg.provider_chain = provider_chain

    last_call = [0.0]
    summary = {"symbols": {}, "new_setups": 0, "heads_ups": 0,
               "invalidations": 0, "stale": [], "errors": {}}

    # Track fallback/recovery notices per scan (one of each per outage).
    fallback_notice_sent = [False]
    recovery_notice_sent = [False]

    for batch_index, symbol in enumerate(symbols or cfg.pairs):
        _batch_pause(batch_index, cfg.api_batch_size, cfg, last_call)
        sym_summary = _process_symbol(
            symbol, cfg, db, now, last_call, alert,
            fallback_notice_sent, recovery_notice_sent)
        summary["errors"].update(sym_summary["errors"])
        summary["stale"].extend(sym_summary["stale"])
        summary["new_setups"] += sym_summary["new_setups"]
        summary["heads_ups"] += sym_summary["heads_ups"]
        summary["invalidations"] += sym_summary["invalidations"]
        summary["symbols"].update(sym_summary["symbols"])

    if alert:
        summary["outbox"] = flush_outbox(db, TelegramSender(dry_run=dry_run))

    # Prune old cached bars so the database does not grow forever.
    try:
        db.prune_bars(cfg.lookback_days, buffer_days=7)
    except Exception:  # noqa: BLE001 — pruning must never block alerts
        pass

    return summary

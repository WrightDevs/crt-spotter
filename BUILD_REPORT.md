# CRT Spotter — build report (2026-12-24)

## What was built

One Python service (standard library only), SQLite, Telegram with
dry-run, no dashboard, in `~/workspace/crt-spotter/`:

- `crt_spotter/engine.py` — approved CRT state machine (C1/C2/C3,
  inside-candle extension to 5, double-sweep/breakout/touch
  rejection, heads-up check).
- `crt_spotter/timeutil.py` + `aggregate.py` — 17:00
  America/New_York day anchor, Sunday 17:00–Friday 17:00 week,
  DST-correct via zoneinfo, Daily/Weekly built from intraday bars,
  low-coverage candles excluded and counted.
- `crt_spotter/tags.py` — prior high/low, HTF FVG (weekly for daily,
  monthly for weekly), last-weekly agreement, sweep session.
  Tags never filter.
- `crt_spotter/db.py` — SQLite `setups` (blank `taken`/`reason`),
  persistent alert outbox (dedup across restarts), state table.
- `crt_spotter/alerts.py` — alert formatting (pair, TF, direction,
  CRH/CRL/EQ, sweep extreme/depth %, C2 close, C3 vs EQ, tags,
  C3 open/close in WAT + NY, data status) and Telegram sender
  (env-var token/chat, dry-run when unconfigured; dry-run does not
  consume alerts).
- Providers (`crt_spotter/providers/`): Yahoo (no key), Twelve Data
  (`TWELVEDATA_API_KEY`), Massive (`MASSIVE_API_KEY`), Dukascopy
  (free bid/ask .bi5, cached/throttled), CSV (MT5 collector export).
  OANDA deliberately not implemented: it appears not to take clients
  from Nigeria, and its API token can trade.
- CLI: `scan-once`, `loop`, `history`, `list-setups`,
  `test-telegram`. Stale-data alert while market open; no filled-in
  prices anywhere.

## Tests

`python3 -m unittest discover -s tests` — **29 tests, all passing**,
covering: DST spring/fall day boundaries, Sunday 17:00 NY open,
weekend gap, weekly bucket, aggregation skipping weekend bars,
bullish + bearish setups, double sweep, breakout close (both sides,
and close exactly on boundary), touch-only/shallow sweep, inside
extension + expiry, no-overlap after setup, heads-up conditions,
duplicate alert prevention across DB reopen (restart), heads-up
once-only, dry-run not consuming alerts, blank taken/reason, alert
format fields, and all five provider parsers.

Live path verified in dry-run (`scan-once --provider yahoo --dry-run
--symbols EURUSD,XAUUSD`): produced a formatted daily SETUP alert, a
weekly HEADS-UP, and a stale-data alert for GC=F. **No Telegram
message was actually sent** (no token configured) — dry-run only.

## Historical proof run

Last 3 months relative to 2026-12-24 (C2 closed 2026-09-24 to
2026-12-24), Yahoo data, all 12 pairs:

- **220 setups: 41 weekly, 179 daily** (98 daily bullish / 81 daily
  bearish; 23 weekly bullish / 18 weekly bearish). No duplicates;
  every C2 close strictly inside its C1 (verified over the CSV).
- Per pair (weekly/daily): EURUSD 2/15, GBPUSD 4/15, USDJPY 4/19,
  AUDUSD 3/12, NZDUSD 3/14, USDCAD 3/11, USDCHF 4/15, EURJPY 4/19,
  GBPJPY 4/17, EURGBP 2/11, XAUUSD 4/14, XAGUSD 4/17.
- Coverage: ~10,000–10,800 intraday bars/pair back to 2025-08-20
  (lookback for C1/tags), 334–348 daily and 70 weekly candles/pair.
  15m bars from 2026-11-04; 60m backfill before that (Yahoo limit).
  1–2 low-coverage daily candles excluded per FX pair, 9 per metal.
- **Caveats:** Yahoo prices are indicative with no bid/ask (assumed
  spread from config used for sweep threshold); XAUUSD/XAGUSD are
  GC=F/SI=F continuous futures proxies, not spot, and are labelled
  as such in every output. Dukascopy (real bid/ask) returned HTTP
  503 repeatedly from this VM, so it could not be used for the proof
  run despite being implemented.
- Outputs: `reports/historical_2026-09-24_2026-12-24.md` (readable,
  every setup with dates/tags + coverage table) and `.csv`.
  Setups also saved to SQLite with blank taken/reason.

## Data recommendation

Twelve Data (Grow ~$29/mo, or free Basic to test) for live spot
coverage of all 12 pairs with a non-trading API key; MT5 CSV
collector if broker-chart fidelity matters most; Yahoo as no-key
fallback. Full comparison with sources in README.

## Still needs Righteous

1. **Telegram:** create bot via @BotFather, put `TELEGRAM_BOT_TOKEN`
   + `TELEGRAM_CHAT_ID` in `.env` (README steps), run
   `test-telegram`.
2. **Data key (optional but recommended):** Twelve Data account +
   `TWELVEDATA_API_KEY`, or set up the MT5 CSV collector. Yahoo
   works without a key in the meantime.
3. **Hosting:** choose where it runs always-on (VPS / home machine /
   cron). `loop` mode or 15-minute cron both work.
4. Chart-check the historical list and confirm pattern dates match
   his broker feed; adjust `assumed_spread`/tick sizes in
   `config.json` if his spreads differ.

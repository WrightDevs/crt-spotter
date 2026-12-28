# CRT Spotter (Weekly + Daily)

A small Python tool that spots Candle Range Theory (CRT) setups on
Weekly and Daily candles and sends a Telegram alert. **Spotter only:**
no entry signals, no stop/target advice, no scoring, no order
execution, and it never asks for credentials that can trade. You do
all analysis and entries yourself.

Standard library only (Python 3.10+). No dashboard. SQLite storage.

## The exact rules it implements

- **C1 (range):** a closed Weekly or Daily candle. CRH = high,
  CRL = low, EQ = midpoint.
- **C2 (turtle soup):** a later candle that trades beyond **one** side
  of C1 by at least `max(2 ticks, current spread)`, leaves the other
  side untouched, and **closes strictly back inside** C1.
  Bullish = CRL swept, bearish = CRH swept.
- **C3** is the candle after C2. The main SETUP alert is sent once,
  when C2 closes (start of C3). A Friday C2 has its C3 on Monday;
  a weekly C2 has its C3 the next week.
- **Not a setup:** both sides swept, C2 closes outside C1 (breakout),
  or price only touches CRH/CRL.
- **Inside candles:** if the next candle stays within C1, the same C1
  is kept for up to 5 candles (`max_inside_candles` in config), then
  it expires.
- No overlapping setups per pair/timeframe: after a setup, C2 becomes
  the next C1 and C3 is judged against it. If C3 sweeps C2's high or
  low (by at least max(2 ticks, spread), other side untouched, closes
  back inside C2's range), that is a new chained setup (bearish if
  C2's high was swept, bullish if C2's low was swept). Chaining repeats
  as long as each new C3 sweeps its predecessor. After an invalid
  C2 (breakout/double sweep/shallow sweep), that candle becomes the
  next C1 candidate.
- **Heads-up (optional, `heads_up_enabled`):** C1 swept but C2 still
  open, checked on each scan (closed 15m bars), labelled
  "developing, not confirmed", at most once per setup.
- **Invalidation:** before a SETUP alert is sent, the forming C3 candle
  is checked. Bearish setup: if C3 trades above CRH by at least
  `max(2 ticks, spread)`, the setup is invalidated. Bullish setup:
  if C3 trades below CRL by at least `max(2 ticks, spread)`,
  invalidated. Invalidated setups are saved to the journal with a
  reason but no live alert is sent. If a setup was already alerted and
  a later scan finds C3 has since re-swept, one INVALIDATED follow-up
  is sent (deduped once per setup). Only checked while C3 is the
  currently-forming candle; once C3 closes, the setup's life is over.
- **No stale alerts:** a SETUP alert is only sent if C3 is the
  currently-forming candle. If a scan replays history and finds a
  setup whose C3 already closed, it is saved to the journal as
  historical/seeded but not alerted. Same for heads-ups.
- The only other alert is a stale-data alert if bars stop arriving
  while the market is open. Missing/stale data is reported, never
  filled in.
- **Tags only, never filters:** swept side ran a prior high/low
  (lookback in config) or an HTF FVG (weekly FVGs for daily setups,
  monthly for weekly), agrees/disagrees with the last weekly setup,
  and sweep session (Asia 17:00–02:00, London 02:00–07:00,
  New York 07:00–17:00, New York time, from the intraday bar that
  made the sweep extreme).

## Candles and time

- Day closes **17:00 America/New_York**; week runs **Sunday 17:00 to
  Friday 17:00** New York. DST via the IANA timezone database.
  Everything is stored in UTC; alerts show WAT and New York times.
- Daily/Weekly candles are built by this tool from intraday (15m)
  bars, mid prices, with spread recorded where the provider gives
  bid/ask. Where no spread is available, the sweep threshold uses
  `assumed_spread` from `config.json` (edit per pair).
- Candles with very low bar coverage (data gaps/holidays) are
  excluded from detection and counted in reports, not silently used.

## Pairs

EURUSD, GBPUSD, USDJPY, AUDUSD, NZDUSD, USDCAD, USDCHF, EURJPY,
GBPJPY, EURGBP, XAUUSD, XAGUSD — editable in `config.json`, along
with tick sizes, assumed spreads, heads-up on/off, inside-candle
limit, stale threshold, tag lookbacks and lookback days.

## Data options (checked 2026-12-24)

| Provider | All 12 incl. XAU/XAG spot? | 15m history | Bid/ask spread | Cost / limits | Notes |
|---|---|---|---|---|---|
| **OANDA v20** | Yes, but account needed | Deep | Yes | Free with account | **Appears not to take clients from Nigeria** ([source](https://dailytrading.tips/ranking/oanda?country=Nigeria)); also an OANDA API token can trade, which this tool must never hold. Not implemented. Verify eligibility yourself before considering it. |
| **Twelve Data** | Yes (XAU/USD, XAG/USD) | Yes, 15min, 5,000 bars/request | No (mid-style OHLC) | Free Basic 8 credits/min, 800/day, personal/non-commercial; Grow from ~$29/mo, 55 credits/min, no daily cap ([pricing summaries](https://agentgid.com/apis/twelve-data/), [explained](https://www.algodataindex.com/pricing/twelve-data-pricing-explained/)) | **Recommended for live use.** Simple API key (cannot trade), all 12 spot symbols. Verify current price/licence and that signup is available to you. |
| **Massive (ex-Polygon)** | Yes (C:XAUUSD, C:XAGUSD) | Yes, minute aggregates, 10+ years on Starter | Bid bars only, no ask/spread | Currencies Basic $0 end-of-day 5 calls/min; Starter $49/mo real-time unlimited ([massive.com/currencies](https://massive.com/currencies)) | Good alternative; bid-only bars mean assumed spread. Individual-use licence. |
| **Dukascopy feed** | Yes | Deep, free 1m bid+ask | Yes, observed spread | Free; server rate-limits (HTTP 503 under load) | Implemented (cached, throttled). Best historical bid/ask source, but it is a historical feed, not a live API, and it returned repeated 503s from the build VM. Check their terms. Background: [dukascopy-downloader](https://pypi.org/project/dukascopy-downloader/). |
| **MT5 broker feed (CSV collector)** | Whatever your broker offers | Broker-dependent | If exported | Free (needs Windows MT5 terminal) | Implemented as CSV import: a collector exports 15m bars to `data/csv/<SYMBOL>.csv` (UTC). Best fidelity to your own charts. No trading credentials touch this tool. |
| **Yahoo Finance** | 10 FX yes; **spot metals no** (GC=F/SI=F futures proxies, labelled) | 15m ~60 trading days, then 60m backfill | No | Free, unofficial endpoint | Used for the proof run so it could run with no key. Indicative prices; check Yahoo's terms. Fine to start, not ideal forever. |

**Recommendation:** start live on **Twelve Data Grow** (or free Basic
to test), or the **MT5 CSV collector** if matching your broker
charts matters more. Keep Yahoo as the no-key fallback.

## Twelve Data credit management (free Basic: 800 credits/day, 8/min)

To avoid burning the daily credit cap on every scan, the tool caches
intraday bars in SQLite (on the Render persistent disk) and only
fetches a small recent window per scan:

- **Backfill (first run):** if the cache doesn't cover `lookback_days`,
  the missing history is fetched once with pagination. This uses
  roughly `lookback_days * 12 pairs / 5000` credits — a one-time cost.
- **Incremental scans:** after backfill, each scan fetches only the
  last `incremental_window_days` (default 3) — exactly 1 API call per
  pair (~12 credits/scan at 30-min intervals, ~576/day).
- **Pacing:** calls are spaced `api_pace_seconds` apart (default 8s),
  with a longer pause between batches of `api_batch_size` pairs, to
  stay under the 8-credits/minute limit.
- **Credit budget guard:** `max_api_credits_per_day` (default 750)
  caps daily usage under the 800 free tier. When reached, fetching is
  skipped for the rest of the UTC day and a clear message is logged.
- **Rate-limit handling:** on HTTP 429 or a Twelve Data rate-limit
  error, the affected symbol is skipped for that scan; no tight retry,
  and other symbols and the outbox flush are not blocked.

Edit `config.json` to tune: `max_api_credits_per_day`, `api_pace_seconds`,
`api_batch_size`, `api_batch_pause_seconds`, `incremental_window_days`,
`api_sleep_enabled` (set `false` to disable pacing, e.g. in tests).

## Provider failover and circuit breaker

To avoid going silent when the primary provider stops (rate limit,
daily cap, outage, bad key), the tool uses a provider chain:

- **`provider_chain`** in `config.json` (default `["twelvedata", "yahoo"]`).
  Per symbol, per scan, providers are tried in order until one returns
  usable bars (no error, last bar not stale). A single-provider setting
  still works as a one-element chain.
- **Circuit breaker:** when a provider returns a rate-limit error
  (HTTP 429 or provider error payload), its circuit is opened:
  - Minute-limit / rate-limit → 70-second cooldown
  - Daily budget exhausted → until UTC midnight
  - Other errors (timeout, 5xx, auth) → 10 minutes, doubling on
    repeated failures up to 1 hour
  While a circuit is open, the provider is skipped. After cooldown it
  goes half-open: the next scan tries it again; success closes the
  circuit, failure reopens with the longer cooldown. Circuit state is
  persisted in SQLite so a restart does not hammer a rate-limited
  provider.
- **Honest labelling:** every alert keeps its existing
  "Data: live/stale (provider, symbol)" line. When a fallback provider
  was used, it says so, e.g.
  `Data: live (yahoo, EURUSD/USD — fallback)`.
- **Fall-back / recovery notices:** one Telegram notice is sent when
  the bot falls back from the primary
  (`CRT SPOTTER — Twelve Data unavailable (<reason>), running on Yahoo
  fallback`) and one when it recovers
  (`CRT SPOTTER — Twelve Data back online`). Both are deduped in the
  outbox: at most one of each per outage.
- **No duplicates across providers:** setup dedup keys are based on
  symbol/timeframe/candle open times, not prices, so the same setup
  spotted via fallback after being alerted via primary (or vice versa)
  alerts only once. Heads-up dedup works the same way.
- **Cached bars record their provider:** fallback bars never silently
  overwrite primary-provider history for the same timestamp; primary
  data is always preferred when both exist.
- **Credit limits still apply:** failover is a safety net, not a
  licence to burn credits. Twelve Data pacing stays within 8/minute,
  and the daily budget guard remains in force. When the budget trips,
  that counts as primary-unavailable and the chain falls back instead
  of pausing scans entirely.
- **All providers fail:** if every provider fails for a symbol, that
  symbol is skipped and the existing stale-data alert logic applies.
  Other symbols and the outbox flush are unaffected.

## Multi-user support

The bot supports multiple Telegram users. Each user registers with
`/start` and gets their own entitlements based on their plan.

- **`provider_chain`** in `config.json` (default `["twelvedata", "yahoo"]`).
- **`multi_user_enabled`** (default `true`) — enables multi-user mode.
- **`default_plan`** (default `"free"`) — plan assigned to new users.
- **`plans`** in `config.json` — defines entitlements per plan:

```json
"plans": {
  "free": {"pairs": ["all"], "heads_up": false, "chart": true, "max_pairs": null},
  "pro":  {"pairs": ["all"], "heads_up": true,  "chart": true, "max_pairs": null}
}
```

- **`CRT_SPOTTER_OWNER_CHAT_ID`** env var — auto-registered on startup
  with plan `owner` (all entitlements). The existing single-chat
  `TELEGRAM_CHAT_ID` still works as a fallback.

### User commands

- `/start` — register and show settings
- `/stop` — pause alerts (status → `stopped`)
- `/start` again — reactivate
- `/help` — CRT explanation and command list
- `/pairs` — toggle which instruments you monitor (respects plan limits)
- `/status` — show your plan, pairs, heads-up, charts, member since

### Owner commands (owner chat only)

- `/users` — count users by plan and status
- `/grant <chat_id> <plan>` — manually upgrade a user (until billing exists)

### Plans and entitlements

All entitlement checks go through a single function
`entitlements_for(user) -> dict`. No other code checks plan names
directly. Entitlement keys: `pairs`, `heads_up`, `chart`, `max_pairs`.

## SaaS-ready structure (no payments yet)

`crt_spotter/billing.py` defines a `PaymentProvider` protocol with
`create_checkout(user, plan)`, `handle_webhook(payload)`, and
`cancel(user)`. A `NullProvider` is the default — it raises
`NotImplementedError` everywhere, making the absence of billing
explicit.

To add payments later:

1. Implement `PaymentProvider` (e.g. Paystack, Flutterwave, Stripe).
2. Call `set_payment_provider(my_provider)` at startup.
3. Wire webhook events to update `subscriptions` and `users.plan`.
4. The `subscriptions` table is already in the schema but unused by
   billing — it's the seam for future integration.

**Important:** Twelve Data's free tier is personal/non-commercial.
Charging users for CRT Spotter alerts requires a paid data plan
(Twelve Data Grow ~$29/mo or similar).

## Setup

Requires Python 3.10+ (uses `zoneinfo`). No pip installs.

```bash
cd crt-spotter
cp .env.example .env   # then fill in only what you use
```

Environment variables (in `.env` or your shell; never commit them):

- `TWELVEDATA_API_KEY` — if using Twelve Data
- `MASSIVE_API_KEY` — if using Massive
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` — for live alerts

### Telegram bot (2 minutes)

1. In Telegram, message **@BotFather**, send `/newbot`, follow the
   prompts. It gives you a bot token — put it in `.env` as
   `TELEGRAM_BOT_TOKEN`. Treat it like a password.
2. Message your new bot anything (e.g. "hi"), then open
   `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser
   and find `"chat":{"id": ...}` — that number is
   `TELEGRAM_CHAT_ID`.
3. Test: `python3 -m crt_spotter test-telegram`

Without token/chat id, everything runs in **dry-run**: alerts are
printed, stored in the outbox as pending (not consumed), and will be
sent once when Telegram is configured. An alert is never sent twice,
including across restarts (persistent SQLite outbox with dedup keys).

## Running

```bash
# Unit tests
python3 -m unittest discover -s tests -v

# Historical proof run (last 3 months) -> reports/*.csv + *.md
python3 -m crt_spotter history --months 3 --provider yahoo --save-db
python3 -m crt_spotter history --months 3 --end 2026-12-24 --provider twelvedata

# One live scan (fetch, detect, alert). Use cron every 15 min, or loop.
python3 -m crt_spotter scan-once --provider twelvedata
python3 -m crt_spotter scan-once --provider yahoo --dry-run
python3 -m crt_spotter loop --provider twelvedata --interval-seconds 900

# Saved setups (journal table has blank taken/reason columns to fill in)
python3 -m crt_spotter list-setups --limit 50
```

Cron example (every 15 minutes, weekdays):

```cron
*/15 * * * 1-5 cd /path/to/crt-spotter && /usr/bin/python3 -m crt_spotter scan-once --provider twelvedata >> data/scan.log 2>&1
```

First live run: historical setups are saved silently; only setups
whose C2 closed within the last day (daily) / week (weekly) alert,
so you won't get spammed with old setups.

## Storage

SQLite at `data/crt_spotter.db`:

- `setups` — every setup, with blank `taken` and `reason` columns
  for your journal.
- `alerts_outbox` — dedup keys, pending/sent status (restart-safe).
- `state` — small key/value store.

## Known limitations

- Yahoo proof data: indicative prices, no spread (assumed spread from
  config), 60m bars before the 15m window, and gold/silver are
  futures proxies (GC=F/SI=F), not spot. Pattern dates should match
  your charts; exact prices will differ slightly by feed.
- Twelve Data / Massive parsers are unit-tested with fixtures but
  were not run against live keys during the build (no keys available).
- Dukascopy provider is implemented and parser-tested, but the feed
  returned HTTP 503 repeatedly from the build VM, so the proof run
  used Yahoo instead.
- Bare CRT is frequent: expect roughly 15–25 detections per pair per
  quarter across Daily+Weekly. Tags help you triage; nothing is
  filtered or scored, by design.
- Always-on running needs a host (small VPS, home machine, or cron
  on any always-on computer). The tool itself is one Python process.

## Deploying on Render

Use a **Background Worker with a persistent disk** (see `render.yaml`),
not a cron job and not a free web service. Render cron jobs cannot
attach a persistent disk, so the SQLite setup/dedup state would reset
between runs and alerts could repeat; free web services spin down.

1. Push this folder to a GitHub/GitLab repo (never commit `.env`).
2. In Render: New > Blueprint, select the repo. `render.yaml` creates
   a Starter background worker with a 1 GB disk mounted at `/data`.
3. When prompted, enter `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`
   (and `TWELVEDATA_API_KEY` if you switch provider; leave blank to
   stay on Yahoo). Also set `CRT_SPOTTER_OWNER_CHAT_ID` to your own
   Telegram chat id for owner commands (`/users`, `/grant`). Secrets
   go in Render's dashboard, never in code.
4. Deploy. The worker runs `python3 -m crt_spotter loop
   --interval-seconds 900`, scanning every 15 minutes. The database
   lives at `/data/crt_spotter.db` on the persistent disk, so dedup
   survives restarts and deploys.
5. Check the worker logs for the first scan summary, and confirm a
   Telegram alert/test arrives before relying on it.

## Metrics dashboard

Set `DASHBOARD_TOKEN` (a long random string) in the environment and the
worker starts an admin dashboard thread reading the same SQLite DB:
user totals/growth, plans, live setups, alerts sent, pair popularity,
API credits and provider health. JSON at `/api/metrics`
(`Authorization: Bearer <token>`), HTML at `/?token=<token>`,
liveness at `/healthz`.

Important: a Render *Background Worker* has no public URL, so the
dashboard is only reachable if the service runs as a Render *Web
Service* (same start command; it binds `$PORT`). Migrating means
creating a Web Service from this repo with a persistent disk and the
same env vars, then stopping the old worker — do not run both against
different disks, or users/alerts state will split. Existing users on
the old disk will need to /start again unless the DB file is copied
across.

<!-- redeploy trigger 2026-12-28 -->

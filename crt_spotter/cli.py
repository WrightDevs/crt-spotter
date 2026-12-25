from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from .alerts import TelegramSender
from .config import load_config, load_dotenv
from .db import Database
from .history import run_history, setups_to_csv, setups_to_markdown
from .scanner import scan_once
from .users import seed_owner


def _parse_end(text: str | None) -> datetime:
    if not text:
        return datetime.now(timezone.utc)
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="crt-spotter",
        description="Weekly + Daily CRT setup spotter (Telegram alerts, "
                    "no trading).")
    parser.add_argument("--config", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("scan-once", help="fetch, detect, alert once")
    p.add_argument("--provider", default=None)
    p.add_argument("--dry-run", action="store_true",
                   help="print Telegram messages instead of sending")
    p.add_argument("--symbols", default=None, help="comma-separated subset")

    p = sub.add_parser("loop", help="scan repeatedly (always-on mode)")
    p.add_argument("--provider", default=None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--interval-seconds", type=int, default=900)

    p = sub.add_parser("history", help="historical setup list (proof run)")
    p.add_argument("--provider", default=None)
    p.add_argument("--months", type=float, default=3)
    p.add_argument("--end", default=None, help="ISO date/datetime, UTC")
    p.add_argument("--symbols", default=None)
    p.add_argument("--out-dir", default="reports")
    p.add_argument("--save-db", action="store_true",
                   help="also save setups to SQLite (taken/reason blank)")

    p = sub.add_parser("list-setups", help="list saved setups")
    p.add_argument("--limit", type=int, default=50)

    sub.add_parser("test-telegram",
                   help="send/print a test message (dry-run if unconfigured)")

    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    load_dotenv(cfg.root)
    symbols = (args.symbols.split(",") if getattr(args, "symbols", None)
               else None)
    # Seed owner from env (backwards compatible — no-op if not set)
    if cfg.owner_chat_id:
        db_tmp = Database(cfg.db_path)
        seed_owner(db_tmp, cfg)
        db_tmp.close()

    if args.command == "test-telegram":
        sender = TelegramSender()
        sent = sender.send("CRT Spotter test message. Spotter only — "
                           "no trading, no advice.")
        print("sent" if sent else "dry-run (TELEGRAM_BOT_TOKEN / "
              "TELEGRAM_CHAT_ID not set)")
        return 0

    if args.command == "history":
        end = _parse_end(args.end)
        setups, coverage, window_start, end = run_history(
            cfg, months=args.months, end=end,
            provider_name=args.provider, symbols=symbols)
        out_dir = Path(args.out_dir)
        if not out_dir.is_absolute():
            out_dir = cfg.root / out_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = f"{window_start.date()}_{end.date()}"
        csv_path = out_dir / f"historical_{stamp}.csv"
        md_path = out_dir / f"historical_{stamp}.md"
        csv_path.write_text(setups_to_csv(setups))
        md_path.write_text(setups_to_markdown(
            setups, coverage, window_start, end,
            args.provider or cfg.provider))
        if args.save_db:
            db = Database(cfg.db_path)
            for s in setups:
                db.save_setup(s)
            db.close()
        print(f"{len(setups)} setups "
              f"({sum(1 for s in setups if s.timeframe=='weekly')} weekly, "
              f"{sum(1 for s in setups if s.timeframe=='daily')} daily)")
        for symbol, cov in coverage.items():
            print(symbol, cov.get("error") or
                  f"{cov['bar_count']} bars, {cov['setups']} setups, "
                  f"{cov['source_symbol']}")
        print(csv_path)
        print(md_path)
        return 0

    db = Database(cfg.db_path)
    try:
        if args.command == "list-setups":
            for row in db.list_setups(args.limit):
                print(f"{row['c2_close_time'][:10]} {row['symbol']} "
                      f"{row['timeframe']} {row['direction']} "
                      f"CRH={row['crh']} CRL={row['crl']} "
                      f"taken={row['taken']!r} reason={row['reason']!r}")
            return 0
        if args.command == "scan-once":
            summary = scan_once(cfg, db, provider_name=args.provider,
                                dry_run=args.dry_run, symbols=symbols)
            print(json.dumps(summary, default=str, indent=2))
            return 0
        if args.command == "loop":
            import threading
            from .bot_commands import poll_loop
            t = threading.Thread(
                target=poll_loop, args=(cfg.db_path, cfg),
                name="telegram-poll", daemon=True)
            t.start()
            print("Telegram command polling thread started", flush=True)
            from .dashboard import start_dashboard
            start_dashboard(cfg.db_path)
            while True:
                summary = scan_once(cfg, db, provider_name=args.provider,
                                    dry_run=args.dry_run)
                print(datetime.now(timezone.utc).isoformat(),
                      json.dumps(summary, default=str), flush=True)
                time.sleep(args.interval_seconds)
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone

from env_loader import load_dotenv
from poller import run_poll_once, run_seed_once, run_range_once
from storage import get_connection, ensure_schema


def parse_args():
    p = argparse.ArgumentParser(description="IDMS Claim Status Poller")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_common(sp):
        sp.add_argument("--env", default=".env", help="Path to .env file (default: .env)")
        sp.add_argument("--url", help="API endpoint URL or IDMS_URL in .env")
        sp.add_argument("--auth", help="X-DMS-Auth token or IDMS_AUTH in .env")
        sp.add_argument("--dist", help="DistCode or DIST_CODE in .env")
        sp.add_argument("--db", help="SQLite DB path or DB_PATH in .env (default: data/idms.sqlite)")
        sp.add_argument("--timeout", type=int, help="HTTP timeout seconds or TIMEOUT in .env (default: 15)")
        sp.add_argument("--retries", type=int, help="HTTP retries or RETRIES in .env (default: 2)")
        sp.add_argument("--lookback-minutes", type=int, help="Lookback window in minutes or LOOKBACK_MINUTES in .env (default: 1440)")

    sp_seed = sub.add_parser("seed", help="Seed watermark from last 24h without storing claims/history")
    add_common(sp_seed)

    sp_poll = sub.add_parser("poll", help="Poll last 24h, store claims + history, update watermark")
    add_common(sp_poll)

    sp_range = sub.add_parser(
        "range",
        help="Poll an explicit UTC window, store claims + history, advance watermark if response max exceeds current",
    )
    add_common(sp_range)
    sp_range.add_argument("--from-utc", required=True, help="Start of window (UTC ISO-8601), e.g. 2025-09-23T00:00:00Z")
    sp_range.add_argument("--to-utc", required=True, help="End of window (UTC ISO-8601), e.g. 2025-09-24T00:00:00Z")

    return p.parse_args()


def main():
    args = parse_args()

    # Load .env first (does nothing if file missing)
    load_dotenv(getattr(args, "env", ".env"))

    # Resolve config from CLI > .env > defaults
    url = args.url or os.getenv("IDMS_URL")
    auth = args.auth or os.getenv("IDMS_AUTH")
    dist = args.dist or os.getenv("DIST_CODE")
    db = args.db or os.getenv("DB_PATH") or os.path.join("data", "idms.sqlite")
    try:
        timeout = args.timeout if args.timeout is not None else int(os.getenv("TIMEOUT", "15"))
    except ValueError:
        timeout = 15
    try:
        retries = args.retries if args.retries is not None else int(os.getenv("RETRIES", "2"))
    except ValueError:
        retries = 2
    # Resolve lookback minutes from CLI or env (no hours backward compatibility)
    try:
        lookback_minutes = args.lookback_minutes if getattr(args, "lookback_minutes", None) is not None else int(os.getenv("LOOKBACK_MINUTES", "1440"))
    except ValueError:
        lookback_minutes = 1440
    if lookback_minutes <= 0:
        lookback_minutes = 1440

    # Validate required
    missing = []
    if not url:
        missing.append("--url or IDMS_URL")
    if not auth:
        missing.append("--auth or IDMS_AUTH")
    if not dist:
        missing.append("--dist or DIST_CODE")
    if missing:
        print("Missing required parameters: " + ", ".join(missing), file=sys.stderr)
        sys.exit(2)

    # Ensure DB directory exists
    db_dir = os.path.dirname(db)
    if db_dir and not os.path.exists(db_dir):
        os.makedirs(db_dir, exist_ok=True)

    with get_connection(db) as conn:
        ensure_schema(conn)

        if args.cmd == "seed":
            run_seed_once(conn, url, auth, dist, timeout, retries, lookback_minutes)
        elif args.cmd == "poll":
            run_poll_once(conn, url, auth, dist, timeout, retries, lookback_minutes)
        elif args.cmd == "range":
            # Parse ISO-8601 (supports trailing 'Z' and offsets), convert to UTC
            def _parse_iso_to_utc(s: str) -> datetime:
                s = (s or "").strip()
                try:
                    s2 = s[:-1] + "+00:00" if s.endswith("Z") else s
                    return datetime.fromisoformat(s2).astimezone(timezone.utc)
                except Exception:
                    raise SystemExit(f"Invalid ISO timestamp for --from-utc/--to-utc: {s}")

            start_dt = _parse_iso_to_utc(args.from_utc)
            end_dt = _parse_iso_to_utc(args.to_utc)
            if end_dt <= start_dt:
                print("--to-utc must be greater than --from-utc", file=sys.stderr)
                sys.exit(2)
            run_range_once(conn, url, auth, dist, timeout, retries, start_dt, end_dt)
        else:
            print("Unknown command", file=sys.stderr)
            sys.exit(2)


if __name__ == "__main__":
    main()

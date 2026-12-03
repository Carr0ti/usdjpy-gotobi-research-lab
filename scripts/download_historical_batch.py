"""Run one resumable batch of Dukascopy USDJPY historical tick collection."""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from gotobi_lab.market_data.batch import run_batch


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        "--start-date",
        default="2003-01-01",
        help="First UTC date, YYYY-MM-DD",
    )
    parser.add_argument(
        "--end-date",
        default="2026-12-31",
        help="Last UTC date inclusive, YYYY-MM-DD",
    )
    parser.add_argument(
        "--database",
        default="data/raw/historical_market_data.sqlite3",
        help="SQLite database path",
    )
    parser.add_argument(
        "--report-dir",
        default="data/reports/historical-batch",
        help="Directory for batch reports",
    )
    parser.add_argument(
        "--max-session-days",
        type=int,
        default=20,
        help="Maximum unfinished FX session dates processed per run",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="Delay between legacy hourly requests in seconds",
    )

    return parser.parse_args()


def main() -> int:
    args = parse_args()

    try:
        start = date.fromisoformat(args.start_date)
        end = date.fromisoformat(args.end_date)
    except ValueError as exc:
        raise SystemExit(f"Invalid date: {exc}") from exc

    if end < start:
        raise SystemExit("--end-date must be on or after --start-date")

    if args.max_session_days < 1:
        raise SystemExit("--max-session-days must be at least 1")

    if args.delay < 0:
        raise SystemExit("--delay cannot be negative")

    report = run_batch(
        start=start,
        end=end,
        database_path=Path(args.database),
        report_dir=Path(args.report_dir),
        max_session_days=args.max_session_days,
        request_delay_seconds=args.delay,
    )

    print("")
    print("Reports:")
    print("  data/reports/historical-batch/historical_batch_report.json")
    print("  data/reports/historical-batch/historical_batch_by_year.csv")
    print("  data/reports/historical-batch/historical_batch_by_date.csv")
    print("")
    print(
        f"Remaining session dates: {report['pending_after_run']}"
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

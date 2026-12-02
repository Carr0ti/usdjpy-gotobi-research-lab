
"""Download resumable Dukascopy USDJPY historical tick data."""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path

from gotobi_lab.market_data.historical import (
    connect_database,
    download_day,
    export_report,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--start-date",
        required=True,
        help="First UTC date, YYYY-MM-DD",
    )
    parser.add_argument(
        "--end-date",
        required=True,
        help="Last UTC date inclusive, YYYY-MM-DD",
    )
    parser.add_argument(
        "--database",
        default="data/raw/historical_market_data.sqlite3",
        help="SQLite database path",
    )
    parser.add_argument(
        "--report",
        default="data/reports/historical_download_report.json",
        help="JSON report output path",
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
    if (end - start).days > 6:
        raise SystemExit("Maximum range is 7 calendar days per run")
    if args.delay < 0:
        raise SystemExit("--delay cannot be negative")

    dates = [
        start + timedelta(days=offset)
        for offset in range((end - start).days + 1)
    ]

    connection = connect_database(Path(args.database))

    try:
        for item in dates:
            result = download_day(
                connection,
                item,
                request_delay_seconds=args.delay,
            )

            print(
                f"{item}: {result['status']} | "
                f"layout={result.get('source_layout') or 'unknown'} | "
                f"ticks={result['tick_count']} | "
                f"fallback={result.get('fallback_used', False)} | "
                f"attempted={result.get('attempted_this_run', False)}"
            )

            if result.get("failed_legacy_hours"):
                print(
                    "  Legacy hourly failures:",
                    result["failed_legacy_hours"],
                )

        report = export_report(
            connection,
            dates,
            Path(args.report),
        )

        daily_successes = sum(
            item["status"] == "success_daily"
            for item in report["days"]
        )
        legacy_days = sum(
            item["status"] == "legacy_hourly_partial"
            for item in report["days"]
        )

        print(f"Report: {args.report}")
        print(f"Daily BI5 successes: {daily_successes}/{len(dates)}")
        print(f"Legacy hourly fallback days: {legacy_days}")
        print("Backtest eligibility: DISABLED")
        print("Existing provisional hourly tables were not modified.")

    finally:
        connection.close()

    # Partial collection is expected. Preserve the database and report.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

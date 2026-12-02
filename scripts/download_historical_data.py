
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
    parser.add_argument("--start-date", required=True, help="First UTC date, YYYY-MM-DD")
    parser.add_argument("--end-date", required=True, help="Last UTC date inclusive")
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
    parser.add_argument("--delay", type=float, default=0.15, help="Delay between requests")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    start = date.fromisoformat(args.start_date)
    end = date.fromisoformat(args.end_date)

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
                f"{result['successful_hour_count']}/24 hours | "
                f"{result['tick_count']} ticks | "
                f"attempted={len(result['attempted_hours_this_run'])} "
                f"skipped={len(result['skipped_successful_hours'])}"
            )

        report = export_report(
            connection,
            dates,
            Path(args.report),
        )

        complete = sum(
            day["status"] == "complete_data_coverage"
            for day in report["days"]
        )

        print(f"Report: {args.report}")
        print(f"Complete-coverage days: {complete}/{len(dates)}")
        print("Decoder remains provisional; no day is backtest-eligible.")

    finally:
        connection.close()

    # Partial data is expected during collection.
    # Preserve and upload the database even when coverage is incomplete.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

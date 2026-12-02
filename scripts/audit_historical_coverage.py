"""Run a read-only historical database coverage and integrity audit."""
from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from pathlib import Path

from gotobi_lab.market_data.coverage import audit_coverage


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-date", default="2003-01-01", help="First UTC date, inclusive")
    parser.add_argument("--end-date", default="2026-12-31", help="Last UTC date, inclusive")
    parser.add_argument("--database", default="data/raw/historical_market_data.sqlite3")
    parser.add_argument("--output-dir", default="data/reports/coverage-audit")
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

    database = Path(args.database)
    if not database.is_file():
        raise SystemExit(f"Historical database not found: {database}")

    # SQLite URI mode=ro prevents accidental schema/data changes.
    connection = sqlite3.connect(f"file:{database.resolve()}?mode=ro", uri=True)
    try:
        report = audit_coverage(connection, start, end, Path(args.output_dir))
    finally:
        connection.close()

    summary = report["summary"]
    print(f"Coverage audit: {summary['start_date_utc']} to {summary['end_date_utc']}")
    print(f"Calendar dates: {summary['calendar_day_count']}")
    print(f"Daily successes: {summary['daily_success_day_count']}")
    print(f"Legacy-hourly days (provisional): {summary['legacy_hourly_day_count']}")
    print(f"Failed dates: {summary['failed_day_count']}")
    print(f"Not attempted: {summary['not_attempted_day_count']}")
    print(f"Stored ticks: {summary['total_ticks']:,}")
    print(f"Verified source files: {summary['successful_source_files_hash_verified']}")
    print(f"Integrity issues: {summary['integrity_issue_count']}")
    print("Backtest eligibility: DISABLED")
    print(f"Reports: {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

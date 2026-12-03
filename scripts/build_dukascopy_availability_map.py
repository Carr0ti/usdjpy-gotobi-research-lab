
"""Build a stratified, read-only Dukascopy historical availability map."""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from gotobi_lab.market_data.availability_map import (
    DEFAULT_SAMPLE_DATES,
    run_availability_map,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        "--dates",
        default=",".join(DEFAULT_SAMPLE_DATES),
        help="Comma-separated representative UTC dates (YYYY-MM-DD)",
    )

    parser.add_argument(
        "--delay",
        type=float,
        default=1.5,
        help="Delay between endpoint requests in seconds",
    )

    parser.add_argument(
        "--output-dir",
        default="data/reports/dukascopy-availability-map",
    )

    return parser.parse_args()


def main() -> int:
    args = parse_args()

    try:
        dates = [
            date.fromisoformat(value.strip())
            for value in args.dates.split(",")
            if value.strip()
        ]
    except ValueError as exc:
        raise SystemExit(f"Invalid date: {exc}") from exc

    report = run_availability_map(
        dates=dates,
        output_dir=Path(args.output_dir),
        delay_seconds=args.delay,
    )

    summary = report["summary"]

    print(f"Availability map version: {report['availability_map_version']}")
    print(f"Sampled dates: {summary['sampled_date_count']}")
    print(f"Daily available dates: {summary['daily_available_date_count']}")
    print(f"Daily 404 dates: {summary['daily_404_date_count']}")
    print(
        "Daily transient failures: "
        f"{summary['daily_transient_failure_count']}"
    )
    print(f"Dates with hourly success: {summary['dates_with_hourly_success']}")
    print(f"Exact overlap matches: {summary['overlap_match_count']}")
    print(f"Exact overlap mismatches: {summary['overlap_mismatch_count']}")
    print("Entire-year absence proven: NO")
    print("Production database modified: NO")
    print("Backtest eligibility: DISABLED")
    print(f"Reports: {args.output_dir}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

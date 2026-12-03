"""Probe Dukascopy daily and legacy hourly BI5 layouts on selected dates."""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from gotobi_lab.market_data.format_probe import run_probe

DEFAULT_DATES = "2003-01-06,2008-01-07,2013-01-07,2018-01-08,2023-01-09,2026-11-27"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dates", default=DEFAULT_DATES,
                        help="Comma-separated UTC dates (YYYY-MM-DD)")
    parser.add_argument("--delay", type=float, default=0.2,
                        help="Delay between requests in seconds")
    parser.add_argument("--output", default="data/reports/dukascopy_format_probe.json")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        days = [date.fromisoformat(item.strip()) for item in args.dates.split(",") if item.strip()]
    except ValueError as exc:
        raise SystemExit(f"Invalid probe date: {exc}") from exc
    if len(set(days)) != len(days):
        raise SystemExit("Probe dates must be unique")
    if not days:
        raise SystemExit("At least one probe date is required")
    if args.delay < 0:
        raise SystemExit("--delay cannot be negative")

    report = run_probe(days, Path(args.output), delay=args.delay)
    summary = report["summary"]
    print(f"Probe version: {report['probe_version']}")
    print(f"Probe dates: {summary['date_count']}")
    print(f"Daily status counts: {summary['daily_status_counts']}")
    print(f"Hourly sample status counts: {summary['hourly_sample_status_counts']}")
    print(f"Dates with successful hourly samples: {summary['dates_with_any_successful_hourly_sample']}")
    print(f"Sampled overlap matches/mismatches: {summary['sampled_overlap_match_count']}/{summary['sampled_overlap_mismatch_count']}")
    print(f"Date conclusions: {summary['date_conclusion_counts']}")
    print("Backtest eligibility: DISABLED")
    print(f"Report: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

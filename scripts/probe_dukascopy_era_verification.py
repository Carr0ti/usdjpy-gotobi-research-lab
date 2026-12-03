"""Run focused 2003-2004 and 2026 Dukascopy BI5 verification."""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from gotobi_lab.market_data.era_verification import (
    DEFAULT_DATES,
    run_era_verification,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dates",
        default=",".join(DEFAULT_DATES),
        help="Comma-separated UTC dates (YYYY-MM-DD)",
    )
    parser.add_argument("--delay", type=float, default=0.2)
    parser.add_argument(
        "--output",
        default="data/reports/dukascopy_era_verification.json",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        days = [
            date.fromisoformat(value.strip())
            for value in args.dates.split(",")
            if value.strip()
        ]
    except ValueError as exc:
        raise SystemExit(f"Invalid verification date: {exc}") from exc

    if not days:
        raise SystemExit("At least one verification date is required")
    if len(set(days)) != len(days):
        raise SystemExit("Verification dates must be unique")
    if args.delay < 0:
        raise SystemExit("--delay cannot be negative")

    report = run_era_verification(Path(args.output), delay=args.delay, days=days)
    summary = report["summary"]
    print(f"Probe version: {report['probe_version']}")
    print(f"Dates checked: {summary['date_count']}")
    print(f"Daily statuses: {summary['daily_status_counts']}")
    print(f"Hourly statuses: {summary['hourly_sample_status_counts']}")
    print(f"Daily/hourly overlap matches: {summary['sampled_overlap_match_count']}")
    print(f"Daily/hourly overlap mismatches: {summary['sampled_overlap_mismatch_count']}")
    print(f"Era evidence: {report['verification_scope']}")
    print("Backtest eligibility: DISABLED")
    print(f"Report: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

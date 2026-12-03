
"""Run bounded recovery checks for selected Dukascopy daily BI5 endpoints."""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from gotobi_lab.market_data.endpoint_recovery import (
    DEFAULT_DATES,
    run_endpoint_recovery,
)
from gotobi_lab.market_data.format_probe import _fetch


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        "--dates",
        default=",".join(DEFAULT_DATES),
        help="Comma-separated UTC dates (YYYY-MM-DD)",
    )

    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
    )

    parser.add_argument(
        "--backoff",
        type=float,
        default=2.0,
    )

    parser.add_argument(
        "--output",
        default="data/reports/dukascopy_endpoint_recovery.json",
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
        raise SystemExit(f"Invalid date: {exc}") from exc

    report = run_endpoint_recovery(
        Path(args.output),
        fetch=_fetch,
        dates=days,
        delay_seconds=args.delay,
        backoff_seconds=args.backoff,
    )

    print(f"Recovery version: {report['recovery_version']}")
    print(f"Summary: {report['summary']}")
    print(f"Policy: {report['policy']}")
    print("Backtest eligibility: DISABLED")
    print(f"Report: {args.output}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

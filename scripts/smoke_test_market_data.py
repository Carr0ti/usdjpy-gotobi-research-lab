
"""Run the two-provider public market-data smoke test."""

import argparse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from gotobi_lab.market_data.smoke import run_smoke_test


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--date",
        help="UTC date to test in YYYY-MM-DD format. Defaults to yesterday UTC.",
    )
    parser.add_argument(
        "--output",
        default="data/smoke_test",
        help="Output directory.",
    )
    args = parser.parse_args()

    if args.date:
        test_date = date.fromisoformat(args.date)
    else:
        test_date = (
            datetime.now(timezone.utc) - timedelta(days=1)
        ).date()

    output_dir = Path(args.output) / test_date.isoformat()
    report = run_smoke_test(test_date, output_dir)

    for provider, result in report["providers"].items():
        print(f"{provider}: {result['status']}")
        if result["status"] == "success":
            print(f"  Data saved under: {output_dir}")
        else:
            print(f"  Error: {result['error']}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())


"""Run the two-provider public market-data smoke test."""

import argparse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from gotobi_lab.market_data.smoke import run_smoke_test


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Test public USDJPY market-data connectivity."
    )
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

    try:
        if args.date:
            test_date = date.fromisoformat(args.date)
        else:
            test_date = (
                datetime.now(timezone.utc) - timedelta(days=1)
            ).date()
    except ValueError as exc:
        parser.error(f"Invalid date. Expected YYYY-MM-DD: {exc}")

    output_dir = Path(args.output) / test_date.isoformat()
    report = run_smoke_test(test_date, output_dir)

    print(f"\nOverall status: {report['overall_status']}")
    print(f"Test date (UTC): {test_date.isoformat()}")

    for provider, result in report["providers"].items():
        print(f"\n{provider}: {result['status']}")

        if result["status"] == "failed":
            print(f"  Error: {result.get('error', 'Unknown error')}")
            continue

        if provider == "dukascopy":
            print(f"  Ticks recovered: {result['tick_count']}")
            print(f"  Successful hours: {result['successful_hours']}/24")
            print(f"  Failed hours: {result['failed_hours']}")
            print(f"  Missing/empty hours: {result['missing_or_empty_hours']}")

        elif provider == "bitget_usdjpyusdt":
            quality = result["quality"]
            print(f"  Candles: {result['candle_count']}")
            print(f"  Zero-volume candles: {quality['zero_volume_candle_count']}")
            print(f"  Nonzero-volume candles: {quality['nonzero_volume_candle_count']}")
            print(f"  Duplicate timestamps: {quality['duplicate_timestamp_count']}")
            print(f"  Invalid candles: {quality['invalid_candle_count']}")
            print(f"  Missing intervals: {len(quality['missing_intervals'])}")

    print(f"\nReport saved under: {output_dir}")
    print("No orders were placed. This test uses public market data only.")

    # Partial success is a useful smoke-test result, not a workflow failure.
    return 1 if report["overall_status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())

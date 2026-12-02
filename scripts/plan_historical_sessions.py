"""Create a session-aware UTC date plan without downloading market data."""
from __future__ import annotations

import argparse
import csv
import json
from datetime import date, timedelta
from pathlib import Path

from gotobi_lab.market_data.session_calendar import classify_utc_date


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-date", default="2003-01-01")
    parser.add_argument("--end-date", default="2026-12-31")
    parser.add_argument("--output-dir", default="data/reports/session-plan")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        start, end = date.fromisoformat(args.start_date), date.fromisoformat(args.end_date)
    except ValueError as exc:
        raise SystemExit(f"Invalid date: {exc}") from exc
    if end < start:
        raise SystemExit("--end-date must be on or after --start-date")

    rows = []
    current = start
    while current <= end:
        rows.append(classify_utc_date(current))
        current += timedelta(days=1)

    output = Path(args.output_dir)
    output.mkdir(parents=True, exist_ok=True)
    csv_path = output / "fx_session_calendar.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    summary = {
        "start_date_utc": start.isoformat(),
        "end_date_utc": end.isoformat(),
        "calendar_day_count": len(rows),
        "expected_fx_session_dates": sum(bool(row["provider_data_expected"]) for row in rows),
        "weekly_market_closed_dates": sum(row["session_class"] == "weekly_market_closed" for row in rows),
        "partial_session_dates": sum(row["session_class"] == "partial_session" for row in rows),
        "schedule_timezone": "America/New_York",
        "schedule_convention": "Sunday 17:00 to Friday 17:00 New York time",
        "japanese_public_holidays_close_global_fx": False,
        "backtest_eligible": False,
        "limitations": [
            "This is a conventional weekly spot-FX schedule, not provider-specific uptime or guaranteed tick coverage.",
            "It does not model broker maintenance, exceptional closures, or instrument-specific outages.",
            "Japanese public holidays are not treated as global FX market closures.",
        ],
    }
    (output / "fx_session_calendar_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(f"UTC dates: {len(rows)}")
    print(f"Expected FX session dates: {summary['expected_fx_session_dates']}")
    print(f"Weekly market-closed dates: {summary['weekly_market_closed_dates']}")
    print("This is a planning calendar only; no data was downloaded or marked backtest-eligible.")
    print(f"Reports: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

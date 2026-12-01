
"""Generate the Gotobi research calendar CSV files."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

from gotobi_lab.calendar.classifications import (
    classify_date,
    event_to_row,
    iter_calendar_days,
)
from gotobi_lab.calendar.gotobi_dates import (
    NEXT_CONVENTION,
    PREVIOUS_CONVENTION,
    generate_gotobi_events,
    group_adjusted_sessions,
)
from gotobi_lab.calendar.japan_holidays import HolidayCalendar
from gotobi_lab.config import load_yaml


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    if not rows:
        raise ValueError(f"Refusing to write an empty calendar file: {path}")

    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(rows[0].keys())

    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()

        for row in rows:
            normalized = {
                key: (
                    "|".join(str(value) for value in item)
                    if isinstance(item, list)
                    else item.isoformat()
                    if hasattr(item, "isoformat")
                    else item
                )
                for key, item in row.items()
            }
            writer.writerow(normalized)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate Japanese Gotobi calendar datasets."
    )
    parser.add_argument("--start-year", type=int, default=2003)
    parser.add_argument("--end-year", type=int, default=2026)
    args = parser.parse_args()

    if args.start_year > args.end_year:
        parser.error("--start-year must not exceed --end-year")

    config = load_yaml("config/calendar.yaml")["calendar"]

    if not config.get("preserve_original_dates", True):
        raise ValueError(
            "preserve_original_dates must remain true for research integrity."
        )

    holiday_config = config["japanese_public_holidays"]
    closure_config = config["customary_bank_closures"]
    substitute_config = config.get("substitute_holidays", {})
    citizens_config = config.get("citizens_holidays", {})

    holiday_path = PROJECT_ROOT / holiday_config["data_file"]

    calendar = HolidayCalendar.from_csv(
        path=holiday_path,
        customary_closures=(
            closure_config["dates"] if closure_config["enabled"] else ()
        ),
        weekend_days=config["weekend_days"],
        require_verified_dates=holiday_config["require_verified_dates"],
        classify_substitute_holidays=substitute_config.get("enabled", True),
        classify_citizens_holidays=citizens_config.get("enabled", True),
    )

    events = generate_gotobi_events(
        start_year=args.start_year,
        end_year=args.end_year,
        calendar=calendar,
        gotobi_days=config["original_gotobi_days"],
    )

    original_dates = {event.original_date for event in events}
    preserve_audit = config.get("preserve_adjustment_reason", True)

    event_rows = [
        event_to_row(event, preserve_adjustment_reason=preserve_audit)
        for event in events
    ]

    previous_sessions = group_adjusted_sessions(events, PREVIOUS_CONVENTION)
    next_sessions = group_adjusted_sessions(events, NEXT_CONVENTION)

    session_rows: list[dict[str, object]] = []

    if config.get("deduplicate_adjusted_sessions", True):
        all_sessions = previous_sessions + next_sessions

        session_rows = [
            {
                "adjusted_date": session["adjusted_date"],
                "convention": session["convention"],
                "original_dates": session["original_dates"],
                "source_event_count": session["source_event_count"],
                "is_merged_session": session["is_merged_session"],
            }
            for session in all_sessions
        ]
    else:
        for convention in (PREVIOUS_CONVENTION, NEXT_CONVENTION):
            for event in events:
                adjusted_date = (
                    event.previous_adjusted_date
                    if convention == PREVIOUS_CONVENTION
                    else event.next_adjusted_date
                )
                session_rows.append(
                    {
                        "adjusted_date": adjusted_date,
                        "convention": convention,
                        "original_dates": [event.original_date],
                        "source_event_count": 1,
                        "is_merged_session": False,
                    }
                )

    classification_rows = [
        classify_date(day, calendar, original_dates)
        for day in iter_calendar_days(args.start_year, args.end_year)
    ]

    output_dir = PROJECT_ROOT / "data" / "processed"

    write_csv(output_dir / "gotobi_events.csv", event_rows)
    write_csv(output_dir / "adjusted_sessions.csv", session_rows)
    write_csv(output_dir / "date_classifications.csv", classification_rows)

    print(f"Research range: {args.start_year}–{args.end_year}")
    print(f"Original Gotobi events: {len(events)}")
    print(f"Previous-adjustment sessions: {len(previous_sessions)}")
    print(f"Next-adjustment sessions: {len(next_sessions)}")
    print(f"Daily classifications: {len(classification_rows)}")
    print(f"Adjustment audit enabled: {preserve_audit}")
    print(f"Output directory: {output_dir}")


if __name__ == "__main__":
    main()

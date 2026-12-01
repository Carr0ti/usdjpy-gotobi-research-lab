
"""Daily and event-level calendar classifications."""

from __future__ import annotations

import json
from datetime import date, timedelta

from gotobi_lab.calendar.gotobi_dates import GotobiEvent
from gotobi_lab.calendar.japan_holidays import HolidayCalendar


def iter_calendar_days(start_year: int, end_year: int):
    """Yield every calendar date in the inclusive year range."""

    if start_year > end_year:
        raise ValueError("start_year must not exceed end_year")

    current = date(start_year, 1, 1)
    final = date(end_year, 12, 31)

    while current <= final:
        yield current
        current += timedelta(days=1)


def classify_date(
    day: date,
    calendar: HolidayCalendar,
    original_gotobi_dates: set[date] | None = None,
) -> dict[str, object]:
    """Classify one date for Gotobi and control-group research."""

    original_gotobi_dates = original_gotobi_dates or set()

    record = calendar.holiday_record(day)
    reasons = calendar.closure_reasons(day)
    category = record.category if record else ""

    return {
        "date": day.isoformat(),
        "weekday": day.strftime("%A"),
        "weekday_number": day.weekday(),
        "is_monday": day.weekday() == 0,
        "is_friday": day.weekday() == 4,
        "is_weekend": day.weekday() in calendar.weekend_days,
        "is_business_day": calendar.is_business_day(day),
        "is_original_gotobi": day in original_gotobi_dates,
        "is_official_holiday": record is not None,
        "official_holiday_name": record.name if record else "",
        "official_holiday_category": category,
        "is_substitute_holiday": category == "substitute_holiday",
        "is_citizens_holiday": category == "citizens_holiday",
        "is_unclassified_statutory_day_off": (
            category == "statutory_day_off_unclassified"
        ),
        "is_customary_bank_closure": (
            day.strftime("%m-%d") in calendar.customary_closures
        ),
        "closure_reasons": "|".join(reasons),
    }


def _path_to_json(
    path: tuple[tuple[str, tuple[str, ...]], ...],
) -> str:
    return json.dumps(
        [
            {"date": skipped_date, "reasons": list(reasons)}
            for skipped_date, reasons in path
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def event_to_row(
    event: GotobiEvent,
    preserve_adjustment_reason: bool = True,
) -> dict[str, object]:
    """Convert a Gotobi event into a CSV-friendly row."""

    row: dict[str, object] = {
        "original_date": event.original_date.isoformat(),
        "previous_adjusted_date": event.previous_adjusted_date.isoformat(),
        "next_adjusted_date": event.next_adjusted_date.isoformat(),
        "original_date_was_business_day": (
            event.original_date_was_business_day
        ),
        "original_closure_reasons": "|".join(
            event.original_closure_reasons
        ),
        "original_weekday": event.original_date.strftime("%A"),
        "is_friday": event.original_date.weekday() == 4,
        "is_monday": event.original_date.weekday() == 0,
    }

    if preserve_adjustment_reason:
        row.update(
            {
                "previous_adjustment_path": _path_to_json(
                    event.previous_adjustment_path
                ),
                "next_adjustment_path": _path_to_json(
                    event.next_adjustment_path
                ),
            }
        )

    return row

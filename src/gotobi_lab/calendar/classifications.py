"""Calendar classifications for Gotobi research and control groups."""

from __future__ import annotations

from datetime import date

from gotobi_lab.calendar.gotobi_dates import GotobiEvent
from gotobi_lab.calendar.japan_holidays import HolidayCalendar


def classify_date(
    day: date,
    calendar: HolidayCalendar,
    original_gotobi_dates: set[date] | None = None,
) -> dict[str, object]:
    """Classify a date without changing its original calendar identity."""
    original_gotobi_dates = original_gotobi_dates or set()

    record = calendar.holiday_record(day)
    reasons = calendar.closure_reasons(day)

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
        "official_holiday_category": record.category if record else "",
        "closure_reasons": "|".join(reasons),
    }


def event_to_row(event: GotobiEvent) -> dict[str, object]:
    """Convert a Gotobi event into a CSV-friendly row."""
    return {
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

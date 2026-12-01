
"""Original Gotobi dates and business-day adjustment conventions."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Iterable

from gotobi_lab.calendar.japan_holidays import HolidayCalendar


GOTOBI_DAYS = (5, 10, 15, 20, 25, 30)

PREVIOUS_CONVENTION = "previous_business_day"
NEXT_CONVENTION = "next_business_day"


@dataclass(frozen=True)
class GotobiEvent:
    """One original Gotobi date and its independent adjustments."""

    original_date: date
    previous_adjusted_date: date
    next_adjusted_date: date
    original_closure_reasons: tuple[str, ...]

    @property
    def original_date_was_business_day(self) -> bool:
        return not self.original_closure_reasons


def generate_original_gotobi_dates(
    start_year: int,
    end_year: int,
    gotobi_days: Iterable[int] = GOTOBI_DAYS,
) -> list[date]:
    """Generate valid Gotobi dates in the requested years.

    The 30th is included only in months that actually have a 30th.
    February is never converted into a month-end Gotobi date.
    """
    if start_year > end_year:
        raise ValueError("start_year must not exceed end_year")

    days = tuple(sorted(set(gotobi_days)))

    if not days or any(day < 1 or day > 31 for day in days):
        raise ValueError("Gotobi days must be valid calendar day numbers.")

    dates: list[date] = []

    for year in range(start_year, end_year + 1):
        for month in range(1, 13):
            for day_number in days:
                try:
                    dates.append(date(year, month, day_number))
                except ValueError:
                    continue

    return dates


def generate_gotobi_events(
    start_year: int,
    end_year: int,
    calendar: HolidayCalendar,
    gotobi_days: Iterable[int] = GOTOBI_DAYS,
) -> list[GotobiEvent]:
    """Generate Gotobi events with previous and next business-day dates.

    Only the requested research years are required initially.
    If an adjustment crosses a year boundary, the holiday calendar
    validates that adjacent date when it is actually evaluated.
    """
    calendar.validate_year_coverage(start_year, end_year)

    events: list[GotobiEvent] = []

    original_dates = generate_original_gotobi_dates(
        start_year,
        end_year,
        gotobi_days,
    )

    for original_date in original_dates:
        reasons = tuple(calendar.closure_reasons(original_date))

        previous_date = calendar.previous_business_day(original_date)
        next_date = calendar.next_business_day(original_date)

        events.append(
            GotobiEvent(
                original_date=original_date,
                previous_adjusted_date=previous_date,
                next_adjusted_date=next_date,
                original_closure_reasons=reasons,
            )
        )

    return events


def group_adjusted_sessions(
    events: Iterable[GotobiEvent],
    convention: str,
) -> list[dict[str, object]]:
    """Group events that map to the same adjusted trading session."""
    if convention not in (PREVIOUS_CONVENTION, NEXT_CONVENTION):
        raise ValueError(
            f"Unsupported adjustment convention: {convention}"
        )

    grouped: dict[date, list[date]] = defaultdict(list)

    for event in events:
        if convention == PREVIOUS_CONVENTION:
            adjusted_date = event.previous_adjusted_date
        else:
            adjusted_date = event.next_adjusted_date

        grouped[adjusted_date].append(event.original_date)

    sessions: list[dict[str, object]] = []

    for adjusted_date in sorted(grouped):
        original_dates = sorted(grouped[adjusted_date])

        sessions.append(
            {
                "adjusted_date": adjusted_date,
                "convention": convention,
                "original_dates": original_dates,
                "source_event_count": len(original_dates),
                "is_merged_session": len(original_dates) > 1,
            }
        )

    return sessions

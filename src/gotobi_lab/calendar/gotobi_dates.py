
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
    previous_adjustment_path: tuple[
        tuple[str, tuple[str, ...]], ...
    ] = ()
    next_adjustment_path: tuple[
        tuple[str, tuple[str, ...]], ...
    ] = ()

    @property
    def original_date_was_business_day(self) -> bool:
        return not self.original_closure_reasons


def generate_original_gotobi_dates(
    start_year: int,
    end_year: int,
    gotobi_days: Iterable[int] = GOTOBI_DAYS,
) -> list[date]:
    """Generate valid Gotobi dates. February 30 is never invented."""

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


def _freeze_trace(
    trace: list[dict[str, object]],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return tuple(
        (
            str(item["date"]),
            tuple(str(reason) for reason in item["reasons"]),
        )
        for item in trace
    )


def generate_gotobi_events(
    start_year: int,
    end_year: int,
    calendar: HolidayCalendar,
    gotobi_days: Iterable[int] = GOTOBI_DAYS,
) -> list[GotobiEvent]:
    """Generate Gotobi events with independent previous/next adjustments."""

    calendar.validate_year_coverage(start_year, end_year)

    events: list[GotobiEvent] = []

    for original_date in generate_original_gotobi_dates(
        start_year, end_year, gotobi_days
    ):
        original_reasons = tuple(calendar.closure_reasons(original_date))

        previous_date, previous_trace = calendar.adjustment_trace(
            original_date, "previous"
        )
        next_date, next_trace = calendar.adjustment_trace(
            original_date, "next"
        )

        events.append(
            GotobiEvent(
                original_date=original_date,
                previous_adjusted_date=previous_date,
                next_adjusted_date=next_date,
                original_closure_reasons=original_reasons,
                previous_adjustment_path=_freeze_trace(previous_trace),
                next_adjustment_path=_freeze_trace(next_trace),
            )
        )

    return events


def group_adjusted_sessions(
    events: Iterable[GotobiEvent],
    convention: str,
) -> list[dict[str, object]]:
    """Group events mapping to the same adjusted session."""

    if convention not in (PREVIOUS_CONVENTION, NEXT_CONVENTION):
        raise ValueError(f"Unsupported adjustment convention: {convention}")

    grouped: dict[date, list[date]] = defaultdict(list)

    for event in events:
        adjusted_date = (
            event.previous_adjusted_date
            if convention == PREVIOUS_CONVENTION
            else event.next_adjusted_date
        )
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

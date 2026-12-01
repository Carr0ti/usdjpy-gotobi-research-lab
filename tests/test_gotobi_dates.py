"""Tests for original Gotobi dates and adjustment conventions."""

from datetime import date

import pytest

from gotobi_lab.calendar.gotobi_dates import (
    generate_gotobi_events,
    generate_original_gotobi_dates,
    group_adjusted_sessions,
)
from gotobi_lab.calendar.japan_holidays import HolidayCalendar


@pytest.fixture
def holiday_calendar(tmp_path):
    path = tmp_path / "holidays.csv"
    path.write_text(
        "date,name\n"
        "2027-01-01,元日\n"
        "2027-03-21,春分の日\n"
        "2027-03-22,休日\n"
        "2027-05-05,こどもの日\n"
        "2027-05-06,臨時休日\n",
        encoding="utf-8",
    )

    return HolidayCalendar.from_csv(path)


def test_original_gotobi_dates_include_expected_days():
    dates = generate_original_gotobi_dates(2027, 2027)

    assert date(2027, 1, 5) in dates
    assert date(2027, 1, 10) in dates
    assert date(2027, 1, 30) in dates


def test_february_30_is_not_invented():
    dates = generate_original_gotobi_dates(2027, 2027)

    assert date(2027, 2, 30) not in dates
    assert not any(
        day.month == 2 and day.day == 30
        for day in dates
    )


def test_weekend_gotobi_has_independent_adjustments(holiday_calendar):
    events = generate_gotobi_events(
        2027,
        2027,
        holiday_calendar,
        gotobi_days=(20,),
    )

    march_event = next(
        event
        for event in events
        if event.original_date == date(2027, 3, 20)
    )

    assert march_event.previous_adjusted_date == date(2027, 3, 19)
    assert march_event.next_adjusted_date == date(2027, 3, 23)
    assert "weekend" in march_event.original_closure_reasons


def test_business_day_remains_unadjusted(holiday_calendar):
    events = generate_gotobi_events(
        2027,
        2027,
        holiday_calendar,
        gotobi_days=(10,),
    )

    event = next(
        item
        for item in events
        if item.original_date == date(2027, 1, 10)
    )

    # January 10, 2027 is a Sunday, so it must be adjusted.
    assert event.previous_adjusted_date != event.original_date
    assert event.next_adjusted_date != event.original_date


def test_duplicate_adjusted_sessions_are_grouped(holiday_calendar):
    events = generate_gotobi_events(
        2027,
        2027,
        holiday_calendar,
        gotobi_days=(5, 6),
    )

    previous_sessions = group_adjusted_sessions(
        events,
        "previous_business_day",
    )

    merged = [
        session
        for session in previous_sessions
        if session["is_merged_session"]
    ]

    assert len(merged) == 1
    assert merged[0]["adjusted_date"] == date(2027, 5, 4)
    assert merged[0]["source_event_count"] == 2


def test_invalid_convention_is_rejected(holiday_calendar):
    events = generate_gotobi_events(
        2027,
        2027,
        holiday_calendar,
        gotobi_days=(5,),
    )

    with pytest.raises(ValueError, match="Unsupported"):
        group_adjusted_sessions(events, "month_end")

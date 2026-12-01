
"""Tests for Japanese holiday and business-day calculations."""

from datetime import date

import pytest

from gotobi_lab.calendar.japan_holidays import (
    HolidayCalendar,
    HolidayCalendarError,
)


@pytest.fixture
def holiday_calendar(tmp_path):
    path = tmp_path / "holidays.csv"
    path.write_text(
        "date,name\n"
        "2026-01-01,元日\n"
        "2026-05-03,憲法記念日\n"
        "2026-05-04,みどりの日\n"
        "2026-05-05,こどもの日\n"
        "2026-05-06,休日\n"
        "2026-09-21,敬老の日\n"
        "2026-09-22,休日\n"
        "2026-09-23,秋分の日\n"
        "2027-01-01,元日\n"
        "2027-03-21,春分の日\n"
        "2027-03-22,休日\n"
        "2027-07-15,休日\n",
        encoding="utf-8",
    )

    return HolidayCalendar.from_csv(path)


def test_official_holiday_is_not_a_business_day(holiday_calendar):
    assert holiday_calendar.is_business_day(date(2026, 5, 5)) is False


def test_saturday_is_not_a_business_day(holiday_calendar):
    assert holiday_calendar.is_business_day(date(2027, 3, 20)) is False


def test_customary_bank_closure_is_not_a_business_day(holiday_calendar):
    assert holiday_calendar.is_business_day(date(2026, 12, 31)) is False


def test_substitute_holiday_is_classified_separately(holiday_calendar):
    record = holiday_calendar.holiday_record(date(2026, 5, 6))

    assert record is not None
    assert record.name == "休日"
    assert record.category == "substitute_holiday"


def test_citizens_holiday_is_classified_separately(holiday_calendar):
    record = holiday_calendar.holiday_record(date(2026, 9, 22))

    assert record is not None
    assert record.name == "休日"
    assert record.category == "citizens_holiday"


def test_2027_substitute_holiday_is_classified(holiday_calendar):
    record = holiday_calendar.holiday_record(date(2027, 3, 22))

    assert record is not None
    assert record.category == "substitute_holiday"


def test_ambiguous_statutory_day_off_is_not_guessed(holiday_calendar):
    record = holiday_calendar.holiday_record(date(2027, 7, 15))

    assert record is not None
    assert record.name == "休日"
    assert record.category == "statutory_day_off_unclassified"
    assert holiday_calendar.is_business_day(date(2027, 7, 15)) is False


def test_previous_business_day_skips_weekend_and_holiday(
    holiday_calendar,
):
    result = holiday_calendar.previous_business_day(date(2027, 3, 20))

    assert result == date(2027, 3, 19)


def test_next_business_day_skips_weekend_and_holiday(
    holiday_calendar,
):
    result = holiday_calendar.next_business_day(date(2027, 3, 20))

    assert result == date(2027, 3, 23)


def test_adjustment_trace_records_every_skipped_date(holiday_calendar):
    adjusted, trace = holiday_calendar.adjustment_trace(
        date(2027, 3, 20),
        "next",
    )

    assert adjusted == date(2027, 3, 23)
    assert [item["date"] for item in trace] == [
        "2027-03-20",
        "2027-03-21",
        "2027-03-22",
    ]
    assert trace[0]["reasons"] == ["weekend"]
    assert "weekend" in trace[1]["reasons"]
    assert "national_holiday" in trace[1]["reasons"]
    assert trace[2]["reasons"] == ["substitute_holiday"]


def test_adjustment_trace_records_new_year_customary_closures(
    holiday_calendar,
):
    adjusted, trace = holiday_calendar.adjustment_trace(
        date(2026, 12, 31),
        "next",
    )

    assert adjusted == date(2027, 1, 4)
    assert [item["date"] for item in trace] == [
        "2026-12-31",
        "2027-01-01",
        "2027-01-02",
        "2027-01-03",
    ]
    assert "customary_bank_closure" in trace[0]["reasons"]
    assert "customary_bank_closure" in trace[1]["reasons"]
    assert "customary_bank_closure" in trace[2]["reasons"]
    assert "customary_bank_closure" in trace[3]["reasons"]


def test_invalid_adjustment_direction_is_rejected(holiday_calendar):
    with pytest.raises(ValueError, match="direction"):
        holiday_calendar.adjustment_trace(
            date(2027, 3, 20),
            "month_end",
        )


def test_missing_verified_year_is_rejected(holiday_calendar):
    with pytest.raises(HolidayCalendarError, match="2028"):
        holiday_calendar.validate_year_coverage(2028, 2028)


def test_missing_csv_is_rejected(tmp_path):
    with pytest.raises(HolidayCalendarError, match="not found"):
        HolidayCalendar.from_csv(tmp_path / "missing.csv")

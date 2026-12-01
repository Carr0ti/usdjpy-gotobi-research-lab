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
        "2027-01-01,元日\n"
        "2027-03-21,春分の日\n"
        "2027-03-22,休日\n"
        "2027-05-03,憲法記念日\n"
        "2027-05-04,みどりの日\n"
        "2027-05-05,こどもの日\n",
        encoding="utf-8",
    )

    return HolidayCalendar.from_csv(path)


def test_official_holiday_is_not_a_business_day(holiday_calendar):
    assert holiday_calendar.is_business_day(date(2027, 5, 5)) is False


def test_saturday_is_not_a_business_day(holiday_calendar):
    assert holiday_calendar.is_business_day(date(2027, 3, 20)) is False


def test_customary_bank_closure_is_not_a_business_day(holiday_calendar):
    assert holiday_calendar.is_business_day(date(2027, 12, 31)) is False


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


def test_substitute_holiday_is_classified(holiday_calendar):
    record = holiday_calendar.holiday_record(date(2027, 3, 22))

    assert record is not None
    assert record.category == "statutory_day_off"


def test_missing_verified_year_is_rejected(holiday_calendar):
    with pytest.raises(HolidayCalendarError, match="2028"):
        holiday_calendar.validate_year_coverage(2028, 2028)


def test_missing_csv_is_rejected(tmp_path):
    with pytest.raises(HolidayCalendarError, match="not found"):
        HolidayCalendar.from_csv(tmp_path / "missing.csv")

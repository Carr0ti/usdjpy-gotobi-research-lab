"""Tests for daily research date classifications."""

from datetime import date

from gotobi_lab.calendar.classifications import (
    classify_date,
    iter_calendar_days,
)
from gotobi_lab.calendar.japan_holidays import HolidayCalendar


def test_friday_and_gotobi_classifications(tmp_path):
    path = tmp_path / "holidays.csv"
    path.write_text(
        "date,name\n"
        "2027-01-01,元日\n",
        encoding="utf-8",
    )

    calendar = HolidayCalendar.from_csv(path)

    result = classify_date(
        date(2027, 1, 15),
        calendar,
        {date(2027, 1, 15)},
    )

    assert result["is_friday"] is True
    assert result["is_monday"] is False
    assert result["is_original_gotobi"] is True
    assert result["is_business_day"] is True


def test_weekend_classification(tmp_path):
    path = tmp_path / "holidays.csv"
    path.write_text(
        "date,name\n"
        "2027-01-01,元日\n",
        encoding="utf-8",
    )

    calendar = HolidayCalendar.from_csv(path)
    result = classify_date(date(2027, 1, 10), calendar)

    assert result["is_weekend"] is True
    assert result["is_business_day"] is False


def test_substitute_and_citizens_holiday_flags(tmp_path):
    path = tmp_path / "holidays.csv"
    path.write_text(
        "date,name\n"
        "2026-05-03,憲法記念日\n"
        "2026-05-04,みどりの日\n"
        "2026-05-05,こどもの日\n"
        "2026-05-06,休日\n"
        "2026-09-21,敬老の日\n"
        "2026-09-22,休日\n"
        "2026-09-23,秋分の日\n",
        encoding="utf-8",
    )

    calendar = HolidayCalendar.from_csv(path)

    substitute = classify_date(date(2026, 5, 6), calendar)
    citizens = classify_date(date(2026, 9, 22), calendar)

    assert substitute["is_substitute_holiday"] is True
    assert substitute["is_citizens_holiday"] is False

    assert citizens["is_citizens_holiday"] is True
    assert citizens["is_substitute_holiday"] is False


def test_full_daily_range_contains_all_days():
    days = list(iter_calendar_days(2003, 2026))
    day_strings = {day.isoformat() for day in days}

    assert len(days) == 8766
    assert days[0] == date(2003, 1, 1)
    assert days[-1] == date(2026, 12, 31)
    assert "2024-02-29" in day_strings
    assert "2025-02-29" not in day_strings

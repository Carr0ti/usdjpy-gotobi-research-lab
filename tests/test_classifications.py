"""Tests for research date classifications."""

from datetime import date

from gotobi_lab.calendar.classifications import classify_date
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

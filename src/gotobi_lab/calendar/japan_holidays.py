"""Verified Japanese public-holiday and customary-closure calendar."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable


class HolidayCalendarError(ValueError):
    """Raised when holiday data is missing or insufficient."""


@dataclass(frozen=True)
class HolidayRecord:
    """One official Japanese holiday or statutory day off."""

    day: date
    name: str
    category: str = "national_holiday"
    verified: bool = True


class HolidayCalendar:
    """Business-day calendar backed by official holiday records."""

    def __init__(
        self,
        holidays: Iterable[HolidayRecord],
        customary_closures: Iterable[str] = (
            "01-01",
            "01-02",
            "01-03",
            "12-31",
        ),
        weekend_days: Iterable[int] = (5, 6),
        require_verified_dates: bool = True,
    ) -> None:
        self.holidays = {record.day: record for record in holidays}
        self.customary_closures = set(customary_closures)
        self.weekend_days = set(weekend_days)
        self.require_verified_dates = require_verified_dates

        if not self.holidays:
            raise HolidayCalendarError("No official holiday records were loaded.")

        self.first_year = min(self.holidays).year
        self.last_year = max(self.holidays).year

        years_with_data = {day.year for day in self.holidays}
        self.years_with_data = years_with_data

    @classmethod
    def from_csv(
        cls,
        path: str | Path,
        customary_closures: Iterable[str] = (
            "01-01",
            "01-02",
            "01-03",
            "12-31",
        ),
        weekend_days: Iterable[int] = (5, 6),
        require_verified_dates: bool = True,
    ) -> "HolidayCalendar":
        """Load normalized date,name CSV data.

        Expected header:
            date,name

        Dates must use ISO format: YYYY-MM-DD.
        """
        file_path = Path(path)

        if not file_path.exists():
            raise HolidayCalendarError(
                f"Official holiday CSV not found: {file_path}. "
                "Run scripts/download_japan_holidays.py first."
            )

        records: list[HolidayRecord] = []

        with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)

            if not reader.fieldnames or not {"date", "name"}.issubset(
                set(reader.fieldnames)
            ):
                raise HolidayCalendarError(
                    "Holiday CSV must contain 'date' and 'name' columns."
                )

            for row_number, row in enumerate(reader, start=2):
                raw_date = (row.get("date") or "").strip()
                name = (row.get("name") or "").strip()

                if not raw_date:
                    continue

                try:
                    holiday_day = date.fromisoformat(raw_date)
                except ValueError as exc:
                    raise HolidayCalendarError(
                        f"Invalid date on CSV row {row_number}: {raw_date}"
                    ) from exc

                if not name:
                    raise HolidayCalendarError(
                        f"Missing holiday name on CSV row {row_number}."
                    )

                records.append(
                    HolidayRecord(
                        day=holiday_day,
                        name=name,
                        category=cls._category_for_name(name),
                        verified=True,
                    )
                )

        return cls(
            holidays=records,
            customary_closures=customary_closures,
            weekend_days=weekend_days,
            require_verified_dates=require_verified_dates,
        )

    @staticmethod
    def _category_for_name(name: str) -> str:
        if "振替" in name:
            return "substitute_holiday"
        if name == "休日":
            return "statutory_day_off"
        return "national_holiday"

    def validate_year_coverage(self, start_year: int, end_year: int) -> None:
        """Require official holiday records for every requested year."""
        if start_year > end_year:
            raise HolidayCalendarError("Start year must not exceed end year.")

        missing = [
            year
            for year in range(start_year, end_year + 1)
            if year not in self.years_with_data
        ]

        if missing and self.require_verified_dates:
            raise HolidayCalendarError(
                "No verified holiday data for year(s): "
                + ", ".join(str(year) for year in missing)
            )

    def holiday_record(self, day: date) -> HolidayRecord | None:
        """Return the official holiday record for a date, if present."""
        self._validate_date_coverage(day)
        return self.holidays.get(day)

    def _validate_date_coverage(self, day: date) -> None:
        if day.year not in self.years_with_data and self.require_verified_dates:
            raise HolidayCalendarError(
                f"No verified Japanese holiday data for {day.year}. "
                "Do not assume future holidays."
            )

    def closure_reasons(self, day: date) -> list[str]:
        """Return every reason that makes a date a non-business day."""
        self._validate_date_coverage(day)

        reasons: list[str] = []

        if day.weekday() in self.weekend_days:
            reasons.append("weekend")

        record = self.holidays.get(day)
        if record is not None:
            reasons.append(record.category)

        month_day = day.strftime("%m-%d")
        if month_day in self.customary_closures:
            reasons.append("customary_bank_closure")

        return reasons

    def is_business_day(self, day: date) -> bool:
        """Return True only when no closure rule applies."""
        return not self.closure_reasons(day)

    def previous_business_day(self, day: date) -> date:
        """Find the nearest business day before or on the given date."""
        candidate = day

        for _ in range(15):
            if self.is_business_day(candidate):
                return candidate
            candidate = date.fromordinal(candidate.toordinal() - 1)

        raise HolidayCalendarError(
            f"Could not find a previous business day near {day}."
        )

    def next_business_day(self, day: date) -> date:
        """Find the nearest business day after or on the given date."""
        candidate = day

        for _ in range(15):
            if self.is_business_day(candidate):
                return candidate
            candidate = date.fromordinal(candidate.toordinal() + 1)

        raise HolidayCalendarError(
            f"Could not find a next business day near {day}."
                  )

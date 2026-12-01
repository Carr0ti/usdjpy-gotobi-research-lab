
"""Verified Japanese public-holiday and customary-closure calendar."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, timedelta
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
            "01-01", "01-02", "01-03", "12-31"
        ),
        weekend_days: Iterable[int] = (5, 6),
        require_verified_dates: bool = True,
    ) -> None:
        records = list(holidays)
        self.holidays = {record.day: record for record in records}
        self.customary_closures = set(customary_closures)
        self.weekend_days = set(weekend_days)
        self.require_verified_dates = require_verified_dates

        if not self.holidays:
            raise HolidayCalendarError("No official holiday records were loaded.")

        self.first_year = min(self.holidays).year
        self.last_year = max(self.holidays).year
        self.years_with_data = {day.year for day in self.holidays}

    @classmethod
    def from_csv(
        cls,
        path: str | Path,
        customary_closures: Iterable[str] = (
            "01-01", "01-02", "01-03", "12-31"
        ),
        weekend_days: Iterable[int] = (5, 6),
        require_verified_dates: bool = True,
        classify_substitute_holidays: bool = True,
        classify_citizens_holidays: bool = True,
    ) -> "HolidayCalendar":
        """Load the normalized official date,name CSV."""

        file_path = Path(path)
        if not file_path.exists():
            raise HolidayCalendarError(
                f"Official holiday CSV not found: {file_path}. "
                "Run scripts/download_japan_holidays.py first."
            )

        raw_records: list[tuple[date, str]] = []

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

                raw_records.append((holiday_day, name))

        raw_by_date = {day: name for day, name in raw_records}
        records: list[HolidayRecord] = []

        for holiday_day, name in raw_records:
            category = cls._infer_category(
                holiday_day=holiday_day,
                name=name,
                raw_by_date=raw_by_date,
                classify_substitute_holidays=classify_substitute_holidays,
                classify_citizens_holidays=classify_citizens_holidays,
            )
            records.append(
                HolidayRecord(
                    day=holiday_day,
                    name=name,
                    category=category,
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
    def _infer_category(
        holiday_day: date,
        name: str,
        raw_by_date: dict[date, str],
        classify_substitute_holidays: bool,
        classify_citizens_holidays: bool,
    ) -> str:
        """Infer the legal type of official CSV entries named '休日'.

        The original official label remains unchanged in HolidayRecord.name.
        Unclear cases are deliberately left unclassified rather than guessed.
        """

        if name != "休日":
            return "national_holiday"

        previous_day = holiday_day - timedelta(days=1)
        next_day = holiday_day + timedelta(days=1)

        if classify_citizens_holidays:
            previous_name = raw_by_date.get(previous_day)
            next_name = raw_by_date.get(next_day)

            if (
                previous_name
                and next_name
                and previous_name != "休日"
                and next_name != "休日"
                and holiday_day.weekday() < 5
            ):
                return "citizens_holiday"

        if classify_substitute_holidays and holiday_day.weekday() < 5:
            for days_back in range(1, 8):
                sunday = holiday_day - timedelta(days=days_back)

                if sunday.weekday() != 6:
                    continue

                sunday_name = raw_by_date.get(sunday)
                if not sunday_name or sunday_name == "休日":
                    continue

                # Every intervening day must be a named national holiday.
                # A missing date or another ambiguous '休日' breaks the chain.
                intervening_days = [
                    sunday + timedelta(days=offset)
                    for offset in range(1, days_back)
                ]

                if all(
                    raw_by_date.get(day)
                    and raw_by_date[day] != "休日"
                    for day in intervening_days
                ):
                    return "substitute_holiday"

        return "statutory_day_off_unclassified"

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

    def _validate_date_coverage(self, day: date) -> None:
        if day.year not in self.years_with_data and self.require_verified_dates:
            raise HolidayCalendarError(
                f"No verified Japanese holiday data for {day.year}. "
                "Do not assume future holidays."
            )

    def holiday_record(self, day: date) -> HolidayRecord | None:
        """Return the official holiday record for a date, if present."""

        self._validate_date_coverage(day)
        return self.holidays.get(day)

    def closure_reasons(self, day: date) -> list[str]:
        """Return every reason that makes a date a non-business day."""

        self._validate_date_coverage(day)
        reasons: list[str] = []

        if day.weekday() in self.weekend_days:
            reasons.append("weekend")

        record = self.holidays.get(day)
        if record is not None:
            reasons.append(record.category)

        if day.strftime("%m-%d") in self.customary_closures:
            reasons.append("customary_bank_closure")

        return reasons

    def is_business_day(self, day: date) -> bool:
        return not self.closure_reasons(day)

    def adjustment_trace(
        self,
        day: date,
        direction: str,
    ) -> tuple[date, list[dict[str, object]]]:
        """Return adjusted date and a complete list of skipped closed dates."""

        if direction not in ("previous", "next"):
            raise ValueError("direction must be 'previous' or 'next'")

        step = -1 if direction == "previous" else 1
        candidate = day
        skipped: list[dict[str, object]] = []

        for _ in range(15):
            reasons = self.closure_reasons(candidate)

            if not reasons:
                return candidate, skipped

            skipped.append(
                {
                    "date": candidate.isoformat(),
                    "reasons": reasons,
                }
            )
            candidate += timedelta(days=step)

        raise HolidayCalendarError(
            f"Could not find a {direction} business day near {day}."
        )

    def previous_business_day(self, day: date) -> date:
        return self.adjustment_trace(day, "previous")[0]

    def next_business_day(self, day: date) -> date:
        return self.adjustment_trace(day, "next")[0]

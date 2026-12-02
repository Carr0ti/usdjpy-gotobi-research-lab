"""Expected global FX trading-session minutes for UTC calendar dates.

The schedule is expressed in America/New_York local time so historical US
DST transitions are handled by the IANA timezone database. This is a broad
spot-FX weekly schedule, not a promise that a particular provider has ticks
for every open minute. Japanese public holidays do not close the global FX
market and are intentionally not used as FX-session closures.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")


def is_fx_market_open(instant_utc: datetime) -> bool:
    """Return whether an aware instant is inside the conventional FX week.

    Convention: opens Sunday 17:00 New York time and closes Friday 17:00
    New York time. Monday through Thursday are continuously open.
    """
    if instant_utc.tzinfo is None:
        raise ValueError("instant_utc must be timezone-aware")
    local = instant_utc.astimezone(NEW_YORK)
    weekday = local.weekday()  # Monday=0 ... Sunday=6
    local_time = local.timetz().replace(tzinfo=None)
    if weekday == 5:  # Saturday
        return False
    if weekday == 6:  # Sunday
        return local_time >= time(17, 0)
    if weekday == 4:  # Friday
        return local_time < time(17, 0)
    return True


def classify_utc_date(day: date) -> dict[str, object]:
    """Classify one UTC date by the number of expected open FX minutes."""
    start = datetime.combine(day, time.min, tzinfo=timezone.utc)
    open_minutes = 0
    for minute in range(24 * 60):
        if is_fx_market_open(start + timedelta(minutes=minute)):
            open_minutes += 1
    return {
        "date_utc": day.isoformat(),
        "weekday_utc": day.strftime("%A"),
        "expected_fx_open_minutes": open_minutes,
        "expected_fx_open_hours": round(open_minutes / 60, 2),
        "session_class": (
            "full_or_near_full_session" if open_minutes >= 20 * 60
            else "partial_session" if open_minutes > 0
            else "weekly_market_closed"
        ),
        "schedule_timezone": "America/New_York",
        "schedule_convention": "Sunday 17:00 to Friday 17:00 New York time",
        "provider_data_expected": open_minutes > 0,
        "backtest_eligible": False,
    }


def iter_session_dates(start: date, end: date):
    """Yield UTC date classifications over an inclusive date range."""
    if end < start:
        raise ValueError("end must be on or after start")
    current = start
    while current <= end:
        yield classify_utc_date(current)
        current += timedelta(days=1)

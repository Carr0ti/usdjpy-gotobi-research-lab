
"""Timezone and timestamp utilities."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo


UTC = ZoneInfo("UTC")
TOKYO = ZoneInfo("Asia/Tokyo")


def now_utc() -> datetime:
    """Return the current UTC-aware datetime."""
    return datetime.now(timezone.utc)


def to_utc(value: datetime) -> datetime:
    """Convert an aware datetime to UTC.

    Naive datetimes are rejected to prevent accidental timezone assumptions.
    """
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Naive datetime is not allowed; provide a timezone-aware value")

    return value.astimezone(UTC)


def to_tokyo(value: datetime) -> datetime:
    """Convert an aware datetime to Tokyo time."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Naive datetime is not allowed; provide a timezone-aware value")

    return value.astimezone(TOKYO)


def parse_utc(value: str) -> datetime:
    """Parse an ISO-8601 timestamp and normalize it to UTC."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return to_utc(parsed)


def format_utc(value: datetime) -> str:
    """Format an aware datetime as an ISO-8601 UTC string."""
    return to_utc(value).isoformat().replace("+00:00", "Z")


def format_tokyo(value: datetime) -> str:
    """Format an aware datetime with its Tokyo timezone offset."""
    return to_tokyo(value).isoformat()

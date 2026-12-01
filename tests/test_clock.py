
"""Tests for UTC and Tokyo timezone utilities."""

from datetime import datetime, timedelta, timezone

import pytest

from gotobi_lab.clock import (
    format_tokyo,
    format_utc,
    now_utc,
    parse_utc,
    to_tokyo,
    to_utc,
)


def test_now_utc_is_timezone_aware():
    value = now_utc()

    assert value.tzinfo is not None
    assert value.utcoffset() == timedelta(0)


def test_utc_to_tokyo_conversion():
    value = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    converted = to_tokyo(value)

    assert converted.hour == 9
    assert converted.minute == 0
    assert converted.utcoffset() == timedelta(hours=9)


def test_tokyo_to_utc_conversion():
    value = datetime(
        2026, 12, 1, 9, 0, tzinfo=timezone(timedelta(hours=9))
    )
    converted = to_utc(value)

    assert converted.hour == 0
    assert converted.day == 1
    assert converted.utcoffset() == timedelta(0)


def test_naive_datetime_is_rejected_by_utc_conversion():
    with pytest.raises(ValueError, match="Naive datetime"):
        to_utc(datetime(2026, 12, 1, 9, 0))


def test_naive_datetime_is_rejected_by_tokyo_conversion():
    with pytest.raises(ValueError, match="Naive datetime"):
        to_tokyo(datetime(2026, 12, 1, 9, 0))


def test_parse_utc_accepts_z_suffix():
    value = parse_utc("2026-12-01T00:00:00Z")

    assert value.year == 2026
    assert value.month == 12
    assert value.day == 1
    assert value.utcoffset() == timedelta(0)


def test_format_utc_uses_z_suffix():
    value = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

    assert format_utc(value) == "2026-12-01T00:00:00Z"


def test_format_tokyo_includes_offset():
    value = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

    assert format_tokyo(value).endswith("+09:00")

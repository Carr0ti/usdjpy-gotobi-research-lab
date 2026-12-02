from datetime import date, datetime, timezone

import pytest

from gotobi_lab.market_data.session_calendar import classify_utc_date, is_fx_market_open


def test_fx_weekly_open_and_close_winter_utc():
    # January: New York is UTC-5; Sunday open=22:00 UTC, Friday close=22:00 UTC.
    assert not is_fx_market_open(datetime(2026, 1, 4, 21, 59, tzinfo=timezone.utc))
    assert is_fx_market_open(datetime(2026, 1, 4, 22, 0, tzinfo=timezone.utc))
    assert is_fx_market_open(datetime(2026, 1, 9, 21, 59, tzinfo=timezone.utc))
    assert not is_fx_market_open(datetime(2026, 1, 9, 22, 0, tzinfo=timezone.utc))
    assert not is_fx_market_open(datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc))


def test_fx_weekly_open_and_close_summer_utc():
    # July: New York is UTC-4; Sunday open=21:00 UTC, Friday close=21:00 UTC.
    assert not is_fx_market_open(datetime(2026, 7, 5, 20, 59, tzinfo=timezone.utc))
    assert is_fx_market_open(datetime(2026, 7, 5, 21, 0, tzinfo=timezone.utc))
    assert is_fx_market_open(datetime(2026, 7, 10, 20, 59, tzinfo=timezone.utc))
    assert not is_fx_market_open(datetime(2026, 7, 10, 21, 0, tzinfo=timezone.utc))


def test_utc_day_expected_minutes_match_winter_weekend_edges():
    sunday = classify_utc_date(date(2026, 1, 4))
    friday = classify_utc_date(date(2026, 1, 9))
    saturday = classify_utc_date(date(2026, 1, 10))
    assert sunday["expected_fx_open_minutes"] == 120
    assert friday["expected_fx_open_minutes"] == 1320
    assert saturday["expected_fx_open_minutes"] == 0
    assert saturday["provider_data_expected"] is False
    assert sunday["backtest_eligible"] is False


def test_timezone_naive_timestamp_is_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        is_fx_market_open(datetime(2026, 1, 5, 12, 0))

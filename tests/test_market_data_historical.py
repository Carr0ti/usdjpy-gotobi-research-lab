
"""Tests for resumable historical market-data downloads."""

from datetime import date

import pytest

from gotobi_lab.market_data.historical import (
    connect_database,
    day_coverage,
    download_day,
    hour_status,
    save_hour_result,
)


@pytest.fixture
def db(tmp_path):
    connection = connect_database(tmp_path / "historical_test.sqlite3")
    try:
        yield connection
    finally:
        connection.close()


def sample_tick(hour: int = 0) -> dict:
    return {
        "timestamp_ms": hour * 3_600_000 + 1_000,
        "bid": 150.123,
        "ask": 150.127,
        "bid_volume": 1.0,
        "ask_volume": 1.0,
    }


def test_successful_hour_is_saved_and_counted(db):
    day = date(2026, 11, 30)

    save_hour_result(
        db,
        day,
        0,
        "success",
        [sample_tick()],
    )

    coverage = day_coverage(db, day)

    assert hour_status(db, day, 0) == "success"
    assert coverage["successful_hours"] == [0]
    assert coverage["successful_hour_count"] == 1
    assert coverage["tick_count"] == 1
    assert coverage["status"] == "incomplete_data_coverage"
    assert coverage["backtest_eligible"] is False


def test_successful_hours_are_skipped_when_resuming(db):
    day = date(2026, 11, 30)

    save_hour_result(
        db,
        day,
        0,
        "success",
        [sample_tick()],
    )

    called_hours = []

    def fake_fetch(requested_day, hour):
        called_hours.append(hour)
        return [], "not_found"

    result = download_day(
        db,
        day,
        fetch_hour=fake_fetch,
        request_delay_seconds=0,
    )

    assert 0 not in called_hours
    assert len(called_hours) == 23
    assert result["skipped_successful_hours"] == [0]
    assert result["attempted_hours_this_run"] == [
        hour for hour in range(24) if hour != 0
    ]


def test_failed_hour_is_retried_on_next_run(db):
    day = date(2026, 11, 30)
    hour_zero_calls = 0

    def fake_fetch(requested_day, hour):
        nonlocal hour_zero_calls

        if hour == 0:
            hour_zero_calls += 1

            if hour_zero_calls == 1:
                raise RuntimeError("Temporary network failure")

            return [sample_tick(hour)], "success"

        return [], "not_found"

    first_result = download_day(
        db,
        day,
        fetch_hour=fake_fetch,
        request_delay_seconds=0,
    )

    assert hour_status(db, day, 0) == "failed"
    assert 0 in first_result["failed_hours"]

    second_result = download_day(
        db,
        day,
        fetch_hour=fake_fetch,
        request_delay_seconds=0,
    )

    assert hour_zero_calls == 2
    assert hour_status(db, day, 0) == "success"
    assert second_result["successful_hours"] == [0]
    assert second_result["tick_count"] == 1


def test_http_404_is_not_treated_as_verified_closure(db):
    day = date(2026, 11, 30)

    def fake_fetch(requested_day, hour):
        return [], "not_found"

    result = download_day(
        db,
        day,
        fetch_hour=fake_fetch,
        request_delay_seconds=0,
    )

    coverage = day_coverage(db, day)

    assert result["status"] == "incomplete_data_coverage"
    assert coverage["successful_hour_count"] == 0
    assert coverage["unverified_hours"] == list(range(24))
    assert coverage["failed_hours"] == []
    assert coverage["backtest_eligible"] is False


def test_attempt_counter_increments_when_hour_is_retried(db):
    day = date(2026, 11, 30)

    save_hour_result(
        db,
        day,
        4,
        "failed",
        [],
        error="First attempt failed",
    )

    save_hour_result(
        db,
        day,
        4,
        "success",
        [sample_tick(4)],
    )

    coverage = day_coverage(db, day)
    hour_four = next(
        item for item in coverage["hour_details"]
        if item["hour_utc"] == 4
    )

    assert hour_four["attempts"] == 2
    assert hour_four["status"] == "success"
    assert hour_four["tick_count"] == 1


def test_invalid_status_is_rejected(db):
    with pytest.raises(ValueError):
        save_hour_result(
            db,
            date(2026, 11, 30),
            0,
            "complete",
            [],
        )

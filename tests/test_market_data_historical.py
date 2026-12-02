
"""Tests for the resumable daily-first Dukascopy historical pipeline."""
from __future__ import annotations

import hashlib
import lzma
import struct
from datetime import date
from pathlib import Path

import pytest

from gotobi_lab.market_data import historical


@pytest.fixture
def db(tmp_path: Path):
    connection = historical.connect_database(
        tmp_path / "historical_test.sqlite3"
    )
    try:
        yield connection
    finally:
        connection.close()


def make_bi5(offsets: list[int]) -> bytes:
    records = b"".join(
        struct.pack(
            ">IIIff",
            offset,
            159700,
            159690,
            1.0,
            1.0,
        )
        for offset in offsets
    )
    return lzma.compress(records)


def test_daily_decoder_uses_milliseconds_from_midnight():
    day = date(2026, 11, 27)
    ticks = historical.decode_bi5(
        make_bi5([161, 43_200_253, 79_199_222]),
        day,
        "daily",
    )
    assert len(ticks) == 3
    assert [row["hour_utc"] for row in ticks] == [0, 12, 21]
    assert ticks[0]["timestamp_ms"] < ticks[1]["timestamp_ms"]


def test_hourly_decoder_uses_milliseconds_from_hour_start():
    day = date(2026, 11, 27)
    ticks = historical.decode_bi5(
        make_bi5([253, 3_598_265]),
        day,
        "hourly",
        12,
    )
    assert len(ticks) == 2
    assert all(row["hour_utc"] == 12 for row in ticks)
    assert ticks[0]["timestamp_ms"] < ticks[1]["timestamp_ms"]


def test_decoder_rejects_out_of_range_daily_offset():
    with pytest.raises(historical.MarketDataError):
        historical.decode_bi5(
            make_bi5([86_400_000]),
            date(2026, 11, 27),
            "daily",
        )


def test_decoder_rejects_non_monotonic_records():
    with pytest.raises(historical.MarketDataError):
        historical.decode_bi5(
            make_bi5([2000, 1000]),
            date(2026, 11, 27),
            "daily",
        )


def test_daily_download_saves_raw_file_hash_and_ticks(db):
    day = date(2026, 11, 27)
    payload = make_bi5([161, 43_200_253])

    def fake_fetch(url):
        assert url.endswith("/27_ticks.bi5")
        return payload, "downloaded", 200, None

    result = historical.download_day(
        db, day, fetch_payload=fake_fetch, request_delay_seconds=0
    )
    source = db.execute(
        """
        SELECT * FROM dukascopy_v11_source_files
        WHERE trading_date=? AND layout='daily'
        """,
        (day.isoformat(),),
    ).fetchone()

    assert result["status"] == "success_daily"
    assert result["source_layout"] == "daily"
    assert result["tick_count"] == 2
    assert source["status"] == "success"
    assert bytes(source["raw_bi5"]) == payload
    assert source["sha256"] == hashlib.sha256(payload).hexdigest()
    assert result["backtest_eligible"] is False


def test_daily_success_does_not_request_legacy_hours(db):
    day = date(2026, 11, 27)
    calls = []
    payload = make_bi5([1000])

    def fake_fetch(url):
        calls.append(url)
        return payload, "downloaded", 200, None

    historical.download_day(
        db, day, fetch_payload=fake_fetch, request_delay_seconds=0
    )
    assert len(calls) == 1
    assert calls[0].endswith("_ticks.bi5")


def test_legacy_fallback_occurs_only_after_daily_404(db):
    day = date(2026, 11, 27)
    calls = []

    def fake_fetch(url):
        calls.append(url)
        if url.endswith("/27_ticks.bi5"):
            return None, "not_found", 404, "HTTP 404"
        return make_bi5([1000]), "downloaded", 200, None

    result = historical.download_day(
        db, day, fetch_payload=fake_fetch, request_delay_seconds=0
    )
    assert result["fallback_used"] is True
    assert result["status"] == "legacy_hourly_partial"
    assert result["tick_count"] == 24
    assert len(calls) == 25
    assert result["backtest_eligible"] is False


def test_daily_server_failure_does_not_trigger_hourly_fallback(db):
    day = date(2026, 11, 27)
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return None, "failed", 503, "HTTP 503"

    result = historical.download_day(
        db, day, fetch_payload=fake_fetch, request_delay_seconds=0
    )
    assert result["status"] == "daily_request_failed"
    assert result["fallback_used"] is False
    assert len(calls) == 1
    assert result["tick_count"] == 0


def test_request_timeout_is_recorded_without_legacy_fallback(db, monkeypatch):
    day = date(2026, 11, 27)
    calls = []

    def fake_request(url):
        calls.append(url)
        raise historical.MarketDataError(
            f"Request failed after retries: {url}. Last error: timed out"
        )

    monkeypatch.setattr(historical, "_request_with_retries", fake_request)

    result = historical.download_day(
        db, day, request_delay_seconds=0
    )
    source = db.execute(
        """
        SELECT status,error,http_status
        FROM dukascopy_v11_source_files
        WHERE trading_date=? AND layout='daily'
        """,
        (day.isoformat(),),
    ).fetchone()

    assert len(calls) == 1
    assert result["status"] == "daily_request_failed"
    assert result["fallback_used"] is False
    assert source["status"] == "failed"
    assert source["http_status"] is None
    assert "timed out" in source["error"]


def test_successful_daily_download_is_skipped_when_resuming(db):
    day = date(2026, 11, 27)
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return make_bi5([1000]), "downloaded", 200, None

    first = historical.download_day(
        db, day, fetch_payload=fake_fetch, request_delay_seconds=0
    )
    second = historical.download_day(
        db, day, fetch_payload=fake_fetch, request_delay_seconds=0
    )

    assert first["status"] == "success_daily"
    assert second["attempted_this_run"] is False
    assert len(calls) == 1


def test_daily_404_is_cached_and_not_requested_again(db):
    day = date(2026, 11, 27)
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return None, "not_found", 404, "HTTP 404"

    first = historical.download_day(
        db, day, fetch_payload=fake_fetch, request_delay_seconds=0
    )
    second = historical.download_day(
        db, day, fetch_payload=fake_fetch, request_delay_seconds=0
    )

    assert first["fallback_used"] is True
    assert second["fallback_used"] is True
    assert len(calls) == 25
    assert calls.count(historical._daily_url(day)) == 1


def test_resume_retries_only_failed_hour_and_keeps_accumulated_ticks(db):
    day = date(2026, 11, 27)
    calls = []
    payload = make_bi5([1000])

    def first_fetch(url):
        calls.append(url)
        if url.endswith("/27_ticks.bi5"):
            return None, "not_found", 404, "HTTP 404"
        if url.endswith("/00h_ticks.bi5"):
            return payload, "downloaded", 200, None
        if url.endswith("/01h_ticks.bi5"):
            return None, "failed", 503, "HTTP 503"
        return None, "not_found", 404, "HTTP 404"

    first = historical.download_day(
        db, day, fetch_payload=first_fetch, request_delay_seconds=0
    )
    assert first["status"] == "legacy_hourly_partial"
    assert first["tick_count"] == 1
    assert first["failed_legacy_hours"] == [1]
    assert len(calls) == 25

    calls.clear()

    def retry_fetch(url):
        calls.append(url)
        assert url.endswith("/01h_ticks.bi5")
        return payload, "downloaded", 200, None

    second = historical.download_day(
        db, day, fetch_payload=retry_fetch, request_delay_seconds=0
    )

    assert second["status"] == "legacy_hourly_partial"
    assert second["tick_count"] == 2
    assert second["failed_legacy_hours"] == []
    assert second["legacy_attempted_hours_this_run"] == [1]
    assert len(calls) == 1

    attempts = db.execute(
        """
        SELECT hour_utc,attempts,status
        FROM dukascopy_v11_source_files
        WHERE trading_date=? AND layout='hourly'
        ORDER BY hour_utc
        """,
        (day.isoformat(),),
    ).fetchall()

    by_hour = {row["hour_utc"]: row for row in attempts}
    assert by_hour[0]["attempts"] == 1
    assert by_hour[0]["status"] == "success"
    assert by_hour[1]["attempts"] == 2
    assert by_hour[1]["status"] == "success"
    assert by_hour[2]["attempts"] == 1
    assert by_hour[2]["status"] == "not_found"


def test_all_terminal_hour_results_are_skipped_on_resume(db):
    day = date(2026, 11, 27)
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return None, "not_found", 404, "HTTP 404"

    historical.download_day(
        db, day, fetch_payload=fake_fetch, request_delay_seconds=0
    )
    assert len(calls) == 25

    calls.clear()
    second = historical.download_day(
        db, day, fetch_payload=fake_fetch, request_delay_seconds=0
    )
    assert len(calls) == 0
    assert second["attempted_this_run"] is False
    assert second["status"] == "legacy_hourly_unavailable"


def test_existing_provisional_tables_are_preserved(db):
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS dukascopy_hour_status (
          trading_date TEXT, hour_utc INTEGER, status TEXT
        )
        """
    )
    db.execute(
        """
        INSERT INTO dukascopy_hour_status
        VALUES('2026-11-30', 4, 'success')
        """
    )
    db.commit()

    historical.download_day(
        db,
        date(2026, 11, 27),
        fetch_payload=lambda url: (
            make_bi5([1000]), "downloaded", 200, None
        ),
        request_delay_seconds=0,
    )

    old_row = db.execute(
        "SELECT status FROM dukascopy_hour_status "
        "WHERE trading_date='2026-11-30' AND hour_utc=4"
    ).fetchone()
    assert old_row["status"] == "success"


def test_export_report_has_v12_summary_and_never_approves_backtests(
    db, tmp_path
):
    day = date(2026, 11, 27)
    report_path = tmp_path / "report.json"

    report = historical.export_report(db, [day], report_path)

    assert report_path.exists()
    assert report["pipeline_version"] == "1.2"
    assert report["summary"]["requested_day_count"] == 1
    assert report["summary"]["total_ticks"] == 0
    assert report["summary"]["backtest_eligible_day_count"] == 0
    assert report["backtest_eligible"] is False
    assert report["days"][0]["backtest_eligible"] is False

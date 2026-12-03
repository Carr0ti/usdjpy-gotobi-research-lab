"""Tests for resumable Dukascopy historical batch collection."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import requests
import pytest

from gotobi_lab.market_data import batch, historical


def _fake_success(db, day, request_delay_seconds=0):
    historical._set_day_status(
        db,
        day,
        "success_daily",
        "daily",
        10,
    )

    return historical.day_coverage(db, day) | {
        "attempted_this_run": True,
        "fallback_used": False,
    }


def _fake_failure(db, day, request_delay_seconds=0):
    historical._set_day_status(
        db,
        day,
        "daily_request_failed",
        "daily",
        0,
        "Simulated temporary failure",
    )

    return historical.day_coverage(db, day) | {
        "attempted_this_run": True,
        "fallback_used": False,
    }


def test_batch_processes_only_configured_number_of_session_dates(
    tmp_path: Path,
):
    calls = []

    def downloader(db, day, request_delay_seconds=0):
        calls.append(day)
        return _fake_success(db, day, request_delay_seconds)

    report = batch.run_batch(
        start=date(2026, 11, 27),
        end=date(2026, 12, 2),
        database_path=tmp_path / "history.sqlite3",
        report_dir=tmp_path / "reports",
        max_session_days=2,
        request_delay_seconds=0,
        downloader=downloader,
    )

    assert calls == [
        date(2026, 11, 27),
        date(2026, 11, 29),
    ]
    assert report["selected_dates_this_run"] == 2
    assert report["pending_after_run"] > 0
    assert report["backtest_eligible"] is False


def test_same_full_range_resumes_at_next_unfinished_session(
    tmp_path: Path,
):
    calls = []

    def downloader(db, day, request_delay_seconds=0):
        calls.append(day)
        return _fake_success(db, day, request_delay_seconds)

    kwargs = {
        "start": date(2026, 11, 27),
        "end": date(2026, 12, 2),
        "database_path": tmp_path / "history.sqlite3",
        "report_dir": tmp_path / "reports",
        "max_session_days": 2,
        "request_delay_seconds": 0,
        "downloader": downloader,
    }

    first = batch.run_batch(**kwargs)
    second = batch.run_batch(**kwargs)

    assert first["selected_dates_this_run"] == 2
    assert second["selected_dates_this_run"] == 2

    assert calls == [
        date(2026, 11, 27),
        date(2026, 11, 29),
        date(2026, 11, 30),
        date(2026, 12, 1),
    ]


def test_failed_date_is_retried_on_next_run(tmp_path: Path):
    calls = []

    def first_downloader(db, day, request_delay_seconds=0):
        calls.append(day)
        return _fake_failure(db, day, request_delay_seconds)

    kwargs = {
        "start": date(2026, 11, 30),
        "end": date(2026, 11, 30),
        "database_path": tmp_path / "history.sqlite3",
        "report_dir": tmp_path / "reports",
        "max_session_days": 1,
        "request_delay_seconds": 0,
    }

    first = batch.run_batch(
        **kwargs,
        downloader=first_downloader,
    )

    second = batch.run_batch(
        **kwargs,
        downloader=_fake_success,
    )

    assert first["pending_after_run"] == 1
    assert second["pending_after_run"] == 0
    assert calls == [date(2026, 11, 30)]


def test_saturday_is_skipped(tmp_path: Path):
    calls = []

    def downloader(db, day, request_delay_seconds=0):
        calls.append(day)
        return _fake_success(db, day, request_delay_seconds)

    report = batch.run_batch(
        start=date(2026, 11, 28),
        end=date(2026, 11, 28),
        database_path=tmp_path / "history.sqlite3",
        report_dir=tmp_path / "reports",
        max_session_days=20,
        request_delay_seconds=0,
        downloader=downloader,
    )

    assert calls == []
    assert report["expected_session_dates_in_range"] == 0
    assert report["selected_dates_this_run"] == 0
    assert report["pending_after_run"] == 0


def test_batch_rejects_invalid_limits(tmp_path: Path):
    with pytest.raises(ValueError, match="at least 1"):
        batch.run_batch(
            start=date(2026, 11, 30),
            end=date(2026, 11, 30),
            database_path=tmp_path / "history.sqlite3",
            report_dir=tmp_path / "reports",
            max_session_days=0,
        )

    with pytest.raises(ValueError, match="negative"):
        batch.run_batch(
            start=date(2026, 11, 30),
            end=date(2026, 11, 30),
            database_path=tmp_path / "history.sqlite3",
            report_dir=tmp_path / "reports",
            request_delay_seconds=-1,
        )


def test_request_timeout_is_recorded_for_later_retry(monkeypatch):
    def fake_get(*args, **kwargs):
        raise requests.Timeout("simulated timeout")

    monkeypatch.setattr(batch.requests, "get", fake_get)

    payload, status, http_status, error = batch.fetch_payload_once(
        "https://example.invalid/test.bi5"
    )

    assert payload is None
    assert status == "failed"
    assert http_status is None
    assert "Timeout" in error


def test_reports_are_written_for_an_empty_or_completed_batch(
    tmp_path: Path,
):
    report_dir = tmp_path / "reports"

    report = batch.run_batch(
        start=date(2026, 11, 28),
        end=date(2026, 11, 28),
        database_path=tmp_path / "history.sqlite3",
        report_dir=report_dir,
        max_session_days=2,
        request_delay_seconds=0,
    )

    assert report["selected_dates_this_run"] == 0
    assert (report_dir / "historical_download_report.json").exists()
    assert (report_dir / "historical_batch_report.json").exists()
    assert (report_dir / "historical_batch_by_date.csv").exists()
    assert (report_dir / "historical_batch_by_year.csv").exists()


def test_reports_are_refreshed_after_processing_a_date(
    tmp_path: Path,
):
    report_dir = tmp_path / "reports"

    report = batch.run_batch(
        start=date(2026, 11, 30),
        end=date(2026, 11, 30),
        database_path=tmp_path / "history.sqlite3",
        report_dir=report_dir,
        max_session_days=1,
        request_delay_seconds=0,
        downloader=_fake_success,
    )

    assert report["selected_dates_this_run"] == 1
    assert report["pending_after_run"] == 0

    saved_report = (
        report_dir / "historical_batch_report.json"
    ).read_text(encoding="utf-8")

    assert '"success_daily"' in saved_report
    assert '"backtest_eligible": false' in saved_report


import json
import lzma
import struct
from datetime import date

import pytest

from gotobi_lab.market_data.endpoint_recovery import (
    run_endpoint_recovery,
)


def _bi5(offsets):
    raw = b"".join(
        struct.pack(
            ">IIIff",
            ms,
            159700,
            159690,
            1.0,
            1.0,
        )
        for ms in offsets
    )
    return lzma.compress(raw)


def test_daily_transient_retries_then_success_and_hourly_overlap_is_checked(
    tmp_path,
):
    daily = _bi5([1000, 3_601_000])
    hourly = _bi5([1000])
    calls = {}

    def fetch(url):
        calls[url] = calls.get(url, 0) + 1

        # June 2, 2003 daily file: day-of-month is 02.
        if url.endswith("/02_ticks.bi5"):
            if calls[url] == 1:
                return None, 503, "HTTP 503"

            return daily, 200, None

        if url.endswith("/00h_ticks.bi5"):
            return hourly, 200, None

        return None, 404, "HTTP 404"

    report = run_endpoint_recovery(
        tmp_path / "recovery.json",
        fetch,
        dates=[date(2003, 6, 2)],
        delay_seconds=0,
        backoff_seconds=0,
        sleep=lambda _: None,
    )

    row = report["dates"][0]

    assert row["daily"]["attempt_count"] == 2
    assert row["daily"]["status"] == "success"
    assert row["overlap_comparisons"][0]["exact_match"] is True
    assert report["summary"]["overlap_match_count"] == 1
    assert report["summary"]["backtest_eligible"] is False

    saved = json.loads(
        (tmp_path / "recovery.json").read_text()
    )

    assert saved["policy"]["production_database_modified"] is False


def test_daily_404_is_terminal_and_hourly_is_not_requested(tmp_path):
    calls = []

    def fetch(url):
        calls.append(url)
        return None, 404, "HTTP 404"

    report = run_endpoint_recovery(
        tmp_path / "recovery.json",
        fetch,
        dates=[date(2026, 11, 27)],
        delay_seconds=0,
        backoff_seconds=0,
        sleep=lambda _: None,
    )

    assert len(calls) == 1
    assert report["dates"][0]["daily"]["status"] == "not_found"
    assert report["dates"][0]["hourly_checks"] == []


def test_transient_retries_are_bounded(tmp_path):
    calls = []

    def fetch(url):
        calls.append(url)
        return None, 503, "HTTP 503"

    report = run_endpoint_recovery(
        tmp_path / "recovery.json",
        fetch,
        dates=[date(2026, 11, 30)],
        delay_seconds=0,
        backoff_seconds=0,
        sleep=lambda _: None,
    )

    assert len(calls) == 3
    assert report["dates"][0]["daily"]["attempt_count"] == 3
    assert report["dates"][0]["daily"]["status"] == "transient_failure"


def test_duplicate_dates_and_negative_delays_rejected(tmp_path):
    fetch = lambda _: (None, 404, "HTTP 404")

    with pytest.raises(ValueError, match="unique"):
        run_endpoint_recovery(
            tmp_path / "x.json",
            fetch,
            dates=[date(2026, 11, 27)] * 2,
        )

    with pytest.raises(ValueError, match="negative"):
        run_endpoint_recovery(
            tmp_path / "x.json",
            fetch,
            dates=[date(2026, 11, 27)],
            delay_seconds=-1,
        )


def test_daily_invalid_payload_does_not_trigger_hourly_requests(tmp_path):
    calls = []

    def fetch(url):
        calls.append(url)
        return b"not-a-bi5", 200, None

    report = run_endpoint_recovery(
        tmp_path / "recovery.json",
        fetch,
        dates=[date(2003, 6, 2)],
        delay_seconds=0,
        backoff_seconds=0,
        sleep=lambda _: None,
    )

    assert report["dates"][0]["daily"]["status"] == "invalid"
    assert report["dates"][0]["hourly_checks"] == []
    assert len(calls) == 1


import lzma
import struct
from datetime import date

import pytest

from gotobi_lab.market_data.availability_map import (
    run_availability_map,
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


def test_daily_success_and_hourly_overlap_are_recorded(tmp_path):
    daily = _bi5([1000])
    hourly = _bi5([1000])
    empty = lzma.compress(b"")

    def fetch(url):
        if url.endswith("/02_ticks.bi5"):
            return daily, 200, None

        if url.endswith("/00h_ticks.bi5"):
            return hourly, 200, None

        return empty, 200, None

    report = run_availability_map(
        dates=[date(2003, 6, 2)],
        output_dir=tmp_path,
        fetch=fetch,
        delay_seconds=0,
        sleep=lambda _: None,
    )

    result = report["dates"][0]

    assert result["daily"]["status"] == "success"
    assert result["availability_category"] == "daily_available"
    assert len(result["daily_hourly_comparisons"]) == 1
    assert result["daily_hourly_comparisons"][0]["exact_match"] is True
    assert report["summary"]["overlap_match_count"] == 1
    assert report["backtest_eligible"] if "backtest_eligible" in report else False
    assert report["policy"]["production_database_modified"] is False
    assert (tmp_path / "dukascopy_availability_map.json").is_file()
    assert (tmp_path / "dukascopy_availability_by_date.csv").is_file()


def test_daily_404_is_not_misreported_as_year_absence(tmp_path):
    def fetch(url):
        return None, 404, "HTTP 404"

    report = run_availability_map(
        dates=[date(2026, 11, 30)],
        output_dir=tmp_path,
        fetch=fetch,
        delay_seconds=0,
        sleep=lambda _: None,
    )

    result = report["dates"][0]

    assert result["daily"]["status"] == "not_found"
    assert result["availability_category"] == "sampled_endpoints_404"
    assert report["summary"]["by_year"]["2026"][
        "absence_of_entire_year_proven"
    ] is False


def test_transient_failure_is_not_called_missing_data(tmp_path):
    def fetch(url):
        return None, 503, "HTTP 503"

    report = run_availability_map(
        dates=[date(2026, 11, 30)],
        output_dir=tmp_path,
        fetch=fetch,
        delay_seconds=0,
        sleep=lambda _: None,
    )

    result = report["dates"][0]

    assert result["daily"]["status"] == "transient_failure"
    assert result["availability_category"] == "daily_transient_failure"
    assert report["summary"]["daily_transient_failure_count"] == 1


def test_weekly_market_closed_date_is_not_probed(tmp_path):
    calls = []

    def fetch(url):
        calls.append(url)
        return None, 503, "Should not be called"

    report = run_availability_map(
        dates=[date(2026, 11, 28)],
        output_dir=tmp_path,
        fetch=fetch,
        delay_seconds=0,
        sleep=lambda _: None,
    )

    result = report["dates"][0]

    assert calls == []
    assert result["availability_category"] == "weekly_market_closed"
    assert result["daily"]["status"] == "not_probed_weekly_market_closed"


def test_duplicate_dates_and_negative_delay_are_rejected(tmp_path):
    fetch = lambda _: (None, 404, "HTTP 404")

    with pytest.raises(ValueError, match="unique"):
        run_availability_map(
            dates=[date(2026, 11, 30)] * 2,
            output_dir=tmp_path,
            fetch=fetch,
            delay_seconds=0,
        )

    with pytest.raises(ValueError, match="negative"):
        run_availability_map(
            dates=[date(2026, 11, 30)],
            output_dir=tmp_path,
            fetch=fetch,
            delay_seconds=-1,
        )

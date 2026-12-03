import json
import lzma
import struct
from datetime import date

from gotobi_lab.market_data.format_probe import probe_date, run_probe


def _bi5(offsets):
    raw = b"".join(
        struct.pack(">IIIff", ms, 159700, 159690, 1.0, 1.0)
        for ms in offsets
    )
    return lzma.compress(raw)


def _urls():
    day = date(2026, 1, 6)
    return day


def test_daily_and_hourly_sample_exact_match():
    daily = _bi5([1000, 3_601_000, 43_201_000])
    hourly = {
        0: _bi5([1000]),
        6: _bi5([]),
        12: _bi5([1_000]),
        18: _bi5([]),
        21: _bi5([]),
    }

    def fetch(url):
        if url.endswith("/06_ticks.bi5"):
            return daily, 200, None
        for hour, payload in hourly.items():
            if url.endswith(f"/{hour:02d}h_ticks.bi5"):
                return payload, 200, None
        return None, 404, "HTTP 404"

    result = probe_date(_urls(), fetch=fetch, delay=0)
    assert result["daily"]["status"] == "success"
    assert result["format_conclusion"] == "daily_and_hourly_equivalent_for_sampled_hours"
    assert all(item["exact_match"] for item in result["daily_hourly_comparisons"])
    assert result["backtest_eligible"] is False


def test_explicit_404_is_not_found_not_generic_failure():
    def fetch(url):
        return None, 404, "HTTP 404"

    result = probe_date(_urls(), fetch=fetch, delay=0)
    assert result["daily"]["status"] == "not_found"
    assert all(row["status"] == "not_found" for row in result["hourly_samples"])
    assert result["format_conclusion"] == "not_found_for_sampled_date_only"


def test_503_is_transient_not_not_found():
    def fetch(url):
        return None, 503, "HTTP 503"

    result = probe_date(_urls(), fetch=fetch, delay=0)
    assert result["daily"]["status"] == "transient_failure"
    assert all(row["status"] == "transient_failure" for row in result["hourly_samples"])
    assert result["format_conclusion"] == "provider_unavailable_or_transient"


def test_timeout_is_transient():
    def fetch(url):
        return None, None, "MarketDataError: timed out"

    result = probe_date(_urls(), fetch=fetch, delay=0)
    assert result["daily"]["status"] == "transient_failure"
    assert result["format_conclusion"] == "provider_unavailable_or_transient"


def test_malformed_download_is_invalid():
    def fetch(url):
        return b"not an lzma BI5 file", 200, None

    result = probe_date(_urls(), fetch=fetch, delay=0)
    assert result["daily"]["status"] == "invalid"
    assert all(row["status"] == "invalid" for row in result["hourly_samples"])
    assert result["format_conclusion"] == "unverified"


def test_daily_hourly_mismatch_is_explicit():
    daily = _bi5([1000])
    different_hour = _bi5([2000])

    def fetch(url):
        if url.endswith("/06_ticks.bi5"):
            return daily, 200, None
        if url.endswith("/00h_ticks.bi5"):
            return different_hour, 200, None
        return None, 404, "HTTP 404"

    result = probe_date(_urls(), fetch=fetch, delay=0)
    assert result["format_conclusion"] == "daily_hourly_mismatch_for_sampled_hours"
    assert result["daily_hourly_comparisons"][0]["exact_match"] is False


def test_hourly_success_after_daily_404_is_reported():
    payload = _bi5([1000])

    def fetch(url):
        if url.endswith("/06_ticks.bi5"):
            return None, 404, "HTTP 404"
        if "h_ticks.bi5" in url:
            return payload, 200, None
        return None, 404, "HTTP 404"

    result = probe_date(_urls(), fetch=fetch, delay=0)
    assert result["daily"]["status"] == "not_found"
    assert result["format_conclusion"] == "hourly_only_verified_daily_endpoint_not_found"


def test_report_has_year_summary_and_never_approves_backtesting(tmp_path):
    def fetch(url):
        return None, 404, "HTTP 404"

    output = tmp_path / "report.json"
    report = run_probe([date(2026, 1, 6)], output, delay=0, fetch=fetch)
    loaded = json.loads(output.read_text(encoding="utf-8"))
    assert report["probe_version"] == "1.3.1"
    assert loaded["summary"]["by_year"]["2026"]["absence_of_entire_year_proven"] is False
    assert loaded["summary"]["backtest_eligible"] is False

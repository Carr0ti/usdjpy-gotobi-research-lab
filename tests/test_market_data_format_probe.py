import lzma
import struct
from datetime import date

from gotobi_lab.market_data.format_probe import probe_date


def _bi5(offsets):
    raw = b"".join(struct.pack(">IIIff", ms, 159700, 159690, 1.0, 1.0) for ms in offsets)
    return lzma.compress(raw)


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

    result = probe_date(date(2026, 1, 6), fetch=fetch, delay=0)
    assert result["daily"]["status"] == "success"
    assert result["format_conclusion"] == "daily_and_hourly_equivalent_for_sampled_hours"
    assert all(item["exact_match"] for item in result["daily_hourly_comparisons"])
    assert result["backtest_eligible"] is False


def test_daily_404_reports_legacy_hourly_availability():
    payload = _bi5([1000])
    def fetch(url):
        if url.endswith("_ticks.bi5") and "/06/" not in url:
            return None, 404, "HTTP 404"
        if "h_ticks.bi5" in url:
            return payload, 200, None
        return None, 404, "HTTP 404"
    result = probe_date(date(2026, 1, 6), fetch=fetch, delay=0)
    assert result["daily"]["http_status"] == 404
    assert result["format_conclusion"] == "legacy_hourly_available_daily_404"


def test_daily_503_does_not_get_mislabelled_as_404():
    def fetch(url):
        return None, 503, "HTTP 503"
    result = probe_date(date(2026, 1, 6), fetch=fetch, delay=0)
    assert result["daily"]["http_status"] == 503
    assert result["format_conclusion"] == "unverified"
    assert result["backtest_eligible"] is False

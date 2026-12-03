import json
import lzma
import struct
from datetime import date

import pytest

from gotobi_lab.market_data.era_verification import (
    DEFAULT_DATES,
    default_probe_dates,
    run_era_verification,
)


def _bi5(offsets):
    raw = b"".join(
        struct.pack(">IIIff", ms, 159700, 159690, 1.0, 1.0)
        for ms in offsets
    )
    return lzma.compress(raw)


def test_default_dates_cover_early_history_and_two_2026_rechecks():
    values = [item.isoformat() for item in default_probe_dates()]
    assert tuple(values) == DEFAULT_DATES
    assert len(values) == len(set(values))
    assert sum(value.startswith(("2003-", "2004-")) for value in values) == 5
    assert values.count("2026-11-27") == 1
    assert values.count("2026-11-30") == 1


def test_era_verification_labels_transient_results_as_inconclusive(tmp_path):
    def fetch(url):
        return None, 503, "HTTP 503"

    output = tmp_path / "era.json"
    report = run_era_verification(
        output,
        delay=0,
        fetch=fetch,
        days=[date(2003, 1, 6), date(2026, 11, 27)],
    )
    saved = json.loads(output.read_text(encoding="utf-8"))

    assert report["probe_version"] == "1.3.2"
    assert saved["verification_scope"]["early_history_2003_2004"]["evidence"][
        "dates_with_transient_or_unavailable_results"
    ] == 1
    assert saved["verification_scope"]["daily_endpoint_recheck_2026"]["evidence"][
        "absence_of_entire_era_proven"
    ] is False
    assert report["backtest_eligible"] is False
    assert report["summary"]["backtest_eligible"] is False


def test_daily_hourly_matches_are_preserved_in_era_report(tmp_path):
    daily = _bi5([1000, 3_601_000])
    hourly = {
        0: _bi5([1000]),
        6: _bi5([]),
        12: _bi5([]),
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

    report = run_era_verification(
        tmp_path / "era.json",
        delay=0,
        fetch=fetch,
        days=[date(2003, 1, 6)],
    )
    evidence = report["verification_scope"]["early_history_2003_2004"]["evidence"]
    assert evidence["verified_layouts"] == ["daily", "hourly"]
    assert evidence["overlap_match_count"] == 1
    assert evidence["overlap_mismatch_count"] == 0


def test_duplicate_dates_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="unique"):
        run_era_verification(
            tmp_path / "era.json",
            days=[date(2003, 1, 6), date(2003, 1, 6)],
        )


def test_empty_dates_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="At least one"):
        run_era_verification(tmp_path / "era.json", days=[])

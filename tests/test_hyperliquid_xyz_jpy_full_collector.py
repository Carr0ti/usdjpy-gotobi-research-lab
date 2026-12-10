
import importlib.util
from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "hyperliquid_xyz_jpy_full_collector.py"
)

SPEC = importlib.util.spec_from_file_location("hl_full_collector", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_target_market_constants():
    assert MODULE.DEX == "xyz"
    assert MODULE.COIN == "xyz:JPY"


def test_all_supported_intervals_are_present():
    expected = {
        "1m", "3m", "5m", "15m", "30m",
        "1h", "2h", "4h", "8h", "12h",
        "1d", "3d", "1w", "1M",
    }
    assert set(MODULE.INTERVALS) == expected


def test_candle_limit_is_documented():
    assert MODULE.MAX_CANDLES == 5000


def test_market_discovery_accepts_qualified_name():
    meta = {
        "universe": [
            {"name": "OTHER", "szDecimals": 2},
            {"name": "xyz:JPY", "szDecimals": 2},
        ]
    }
    market, index = MODULE.find_market(meta)
    assert market["name"] == "xyz:JPY"
    assert index == 1


def test_market_discovery_accepts_jpy_name():
    meta = {
        "universe": [
            {"name": "JPY", "szDecimals": 2},
        ]
    }
    market, index = MODULE.find_market(meta)
    assert market["name"] == "JPY"
    assert index == 0


def test_market_discovery_rejects_wrong_market():
    meta = {
        "universe": [
            {"name": "BTC", "szDecimals": 5},
        ]
    }
    market, index = MODULE.find_market(meta)
    assert market is None
    assert index is None


def test_archive_manifest_does_not_claim_download():
    manifest = MODULE.archive_reference_manifest()
    assert manifest["status"] == "reference_only_not_downloaded"


def test_archive_manifest_mentions_requester_pays():
    manifest = MODULE.archive_reference_manifest()
    assert any("requester-pays" in note for note in manifest["notes"])


def test_no_private_key_or_order_endpoint_in_collector():
    source = SCRIPT.read_text(encoding="utf-8")
    assert "private_key" not in source.lower()
    assert '"type": "order"' not in source
    assert '"type": "placeOrder"' not in source


def test_websocket_capture_zero_is_disabled(tmp_path):
    result = MODULE.collect_websocket(tmp_path, 0)
    assert result["enabled"] is False


def test_monthly_filename_does_not_collide_with_one_minute():
    assert MODULE.candle_filename("1m") == "candles_1m.json"
    assert MODULE.candle_filename("1M") == "candles_1month.json"


def test_expected_minute_timestamps_are_aligned():
    start = 60_001
    end = 180_000
    result = MODULE.expected_candle_times("1m", start, end)
    assert result == [120_000, 180_000]


def test_pagination_collects_more_than_5000_candles(monkeypatch):
    step = 60_000
    start = 0
    end = 5001 * step
    calls = []

    def fake_api_post(payload):
        req = payload["req"]
        calls.append(req)
        first = req["startTime"]
        last = req["endTime"]
        return [
            {"t": timestamp, "T": timestamp + step - 1}
            for timestamp in range(first, last + 1, step)
        ]

    monkeypatch.setattr(MODULE, "api_post", fake_api_post)
    monkeypatch.setattr(MODULE.time, "sleep", lambda _: None)

    result = MODULE.collect_interval_candles("1m", start, end)

    assert len(calls) == 2
    assert len(result["candles"]) == 5002
    assert result["pages"] == 2
    assert result["missing_timestamps"] == []
    assert result["coverage_complete"] is True


def test_pagination_deduplicates_duplicate_timestamps(monkeypatch):
    step = 60_000

    def fake_api_post(payload):
        req = payload["req"]
        first = req["startTime"]
        last = req["endTime"]
        rows = [
            {"t": timestamp, "value": timestamp}
            for timestamp in range(first, last + 1, step)
        ]
        if first == 0:
            rows.append({"t": 0, "value": "duplicate"})
        return rows

    monkeypatch.setattr(MODULE, "api_post", fake_api_post)
    monkeypatch.setattr(MODULE.time, "sleep", lambda _: None)

    result = MODULE.collect_interval_candles(
        "1m",
        0,
        10 * step,
    )

    timestamps = [item["t"] for item in result["candles"]]
    assert timestamps == sorted(set(timestamps))


def test_pagination_reports_missing_timestamps(monkeypatch):
    step = 60_000

    def fake_api_post(payload):
        req = payload["req"]
        return [
            {"t": timestamp}
            for timestamp in range(
                req["startTime"],
                req["endTime"] + 1,
                step,
            )
            if timestamp != 2 * step
        ]

    monkeypatch.setattr(MODULE, "api_post", fake_api_post)
    monkeypatch.setattr(MODULE.time, "sleep", lambda _: None)

    result = MODULE.collect_interval_candles(
        "1m",
        0,
        4 * step,
    )

    assert result["coverage_complete"] is False
    assert result["missing_timestamps"] == [2 * step]


def test_empty_api_response_is_not_reported_as_complete(monkeypatch):
    monkeypatch.setattr(MODULE, "api_post", lambda _: [])
    result = MODULE.collect_interval_candles(
        "1m",
        0,
        4 * 60_000,
    )

    assert result["candles"] == []
    assert result["coverage_complete"] is False
    assert len(result["missing_timestamps"]) == 5


def test_monthly_expected_timestamps_use_calendar_months():
    start = 1_704_067_200_000  # 2024-01-01 UTC
    end = 1_709_251_200_000    # 2024-03-01 UTC
    result = MODULE.expected_candle_times("1M", start, end)

    assert len(result) == 3

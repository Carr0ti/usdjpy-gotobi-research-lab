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

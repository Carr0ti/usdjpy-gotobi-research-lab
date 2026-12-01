
"""Small public-data connectivity tests for Dukascopy and Bitget."""

from __future__ import annotations

import csv
import json
import lzma
import struct
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests


BITGET_BASE = "https://api.bitget.com"
DUKASCOPY_BASE = "https://datafeed.dukascopy.com/datafeed"
BITGET_PRODUCT_TYPE = "USDT-FUTURES"
BITGET_SYMBOL = "USDJPYUSDT"
REQUEST_TIMEOUT = 30
USER_AGENT = "USDJPY-Gotobi-Research-Lab/0.1"


class MarketDataError(RuntimeError):
    """Raised when a market-data response is unavailable or invalid."""


def utc_timestamp(value: datetime) -> int:
    """Convert an aware datetime to Unix milliseconds."""
    if value.tzinfo is None:
        raise ValueError("Datetime must be timezone-aware")
    return int(value.astimezone(timezone.utc).timestamp() * 1000)


def decode_dukascopy_bi5(
    payload: bytes,
    hour_start: datetime,
    point_value: float = 1000.0,
) -> list[dict[str, Any]]:
    """Decode one Dukascopy hourly USDJPY tick file.

    Record layout: big-endian uint32 timestamp, uint32 ask, uint32 bid,
    float32 ask volume, float32 bid volume.
    """
    if hour_start.tzinfo is None:
        raise ValueError("hour_start must be timezone-aware")
    if point_value <= 0:
        raise ValueError("point_value must be positive")

    if not payload:
        return []

    try:
        raw = lzma.decompress(payload)
    except lzma.LZMAError as exc:
        raise MarketDataError("Unable to decompress Dukascopy BI5 payload") from exc

    record_size = 20
    if len(raw) % record_size:
        raise MarketDataError(
            f"Invalid BI5 payload size: {len(raw)} bytes is not divisible by 20"
        )

    hour_start = hour_start.astimezone(timezone.utc).replace(
        minute=0, second=0, microsecond=0
    )

    ticks: list[dict[str, Any]] = []

    for offset in range(0, len(raw), record_size):
        milliseconds, ask_raw, bid_raw, ask_volume, bid_volume = struct.unpack(
            ">IIIff", raw[offset : offset + record_size]
        )

        timestamp = hour_start + timedelta(milliseconds=milliseconds)
        ask = ask_raw / point_value
        bid = bid_raw / point_value

        if ask <= 0 or bid <= 0 or ask < bid:
            continue

        ticks.append(
            {
                "timestamp_utc": timestamp.isoformat(),
                "timestamp_ms": utc_timestamp(timestamp),
                "bid": bid,
                "ask": ask,
                "bid_volume": float(bid_volume),
                "ask_volume": float(ask_volume),
            }
        )

    return ticks


def _get_json(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    headers = {"User-Agent": USER_AGENT}
    response = requests.get(
        url,
        params=params,
        headers=headers,
        timeout=REQUEST_TIMEOUT,
    )

    if response.status_code == 404:
        raise MarketDataError(f"Resource not found: {response.url}")

    response.raise_for_status()

    try:
        result = response.json()
    except ValueError as exc:
        raise MarketDataError("Provider returned invalid JSON") from exc

    if not isinstance(result, dict):
        raise MarketDataError("Provider returned an unexpected JSON structure")

    if result.get("code") not in (None, "00000", 0):
        raise MarketDataError(
            f"Bitget API error {result.get('code')}: {result.get('msg')}"
        )

    return result


def fetch_bitget_contracts() -> list[dict[str, Any]]:
    """Retrieve public Bitget USDT-futures contract specifications."""
    result = _get_json(
        f"{BITGET_BASE}/api/v2/mix/market/contracts",
        {"productType": BITGET_PRODUCT_TYPE},
    )

    contracts = result.get("data")
    if not isinstance(contracts, list):
        raise MarketDataError("Bitget contract response has no data list")

    return contracts


def fetch_bitget_usdjpy_contract() -> dict[str, Any]:
    """Find the exact USDJPYUSDT contract; never assume it exists."""
    contracts = fetch_bitget_contracts()

    matches = [
        item
        for item in contracts
        if str(item.get("symbol", "")).upper() == BITGET_SYMBOL
    ]

    if not matches:
        available = [
            str(item.get("symbol"))
            for item in contracts
            if "USDJPY" in str(item.get("symbol", "")).upper()
        ]
        raise MarketDataError(
            f"{BITGET_SYMBOL} was not found in {BITGET_PRODUCT_TYPE}. "
            f"Related symbols returned: {available}"
        )

    return matches[0]


def fetch_bitget_candles(
    start: datetime,
    end: datetime,
    limit: int = 100,
) -> list[list[str]]:
    """Fetch a bounded sample of Bitget historical one-minute candles."""
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("start and end must be timezone-aware")
    if end <= start:
        raise ValueError("end must be later than start")
    if (end - start) > timedelta(days=90):
        raise ValueError("Bitget historical request window cannot exceed 90 days")
    if not 1 <= limit <= 200:
        raise ValueError("Bitget history-candle limit must be between 1 and 200")

    params = {
        "symbol": BITGET_SYMBOL,
        "productType": BITGET_PRODUCT_TYPE,
        "granularity": "1m",
        "startTime": str(utc_timestamp(start)),
        "endTime": str(utc_timestamp(end)),
        "limit": str(limit),
    }

    result = _get_json(
        f"{BITGET_BASE}/api/v2/mix/market/history-candles",
        params,
    )

    candles = result.get("data")
    if not isinstance(candles, list):
        raise MarketDataError("Bitget candle response has no data list")

    normalized = []
    for candle in candles:
        if not isinstance(candle, list) or len(candle) < 5:
            continue
        normalized.append(candle)

    normalized.sort(key=lambda item: int(item[0]))
    return normalized


def fetch_dukascopy_day(day: date) -> list[dict[str, Any]]:
    """Download all available hourly USDJPY BI5 files for one UTC date."""
    ticks: list[dict[str, Any]] = []
    missing_hours: list[int] = []

    for hour in range(24):
        hour_start = datetime.combine(
            day,
            dt_time(hour=hour),
            tzinfo=timezone.utc,
        )

        # Dukascopy uses zero-indexed months in its datafeed path.
        url = (
            f"{DUKASCOPY_BASE}/USDJPY/"
            f"{day.year}/{day.month - 1:02d}/{day.day:02d}/"
            f"{hour:02d}h_ticks.bi5"
        )

        response = requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT,
        )

        if response.status_code == 404:
            missing_hours.append(hour)
            continue

        response.raise_for_status()

        if not response.content:
            missing_hours.append(hour)
            continue

        hour_ticks = decode_dukascopy_bi5(response.content, hour_start)
        ticks.extend(hour_ticks)

        # Be polite to the data provider.
        time.sleep(0.15)

    ticks.sort(key=lambda item: item["timestamp_ms"])

    return ticks


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    """Write dictionaries to CSV."""
    if not rows:
        path.write_text("", encoding="utf-8")
        return

    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def run_smoke_test(test_date: date, output_dir: Path) -> dict[str, Any]:
    """Run both providers and save raw/normalized smoke-test outputs."""
    output_dir.mkdir(parents=True, exist_ok=True)

    report: dict[str, Any] = {
        "test_date_utc": test_date.isoformat(),
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "paper_trading_only": True,
        "providers": {},
    }

    # Dukascopy tick test
    try:
        ticks = fetch_dukascopy_day(test_date)
        if not ticks:
            raise MarketDataError("No Dukascopy ticks returned for this date")

        write_csv(output_dir / "dukascopy_usdjpy_ticks.csv", ticks)

        report["providers"]["dukascopy"] = {
            "status": "success",
            "tick_count": len(ticks),
            "first_timestamp_utc": ticks[0]["timestamp_utc"],
            "last_timestamp_utc": ticks[-1]["timestamp_utc"],
            "first_bid": ticks[0]["bid"],
            "first_ask": ticks[0]["ask"],
        }
    except Exception as exc:
        report["providers"]["dukascopy"] = {
            "status": "failed",
            "error": str(exc),
        }

    # Bitget contract metadata and one-hour candle sample
    try:
        contract = fetch_bitget_usdjpy_contract()

        start = datetime.combine(
            test_date,
            dt_time(hour=12),
            tzinfo=timezone.utc,
        )
        end = start + timedelta(hours=1)

        candles = fetch_bitget_candles(start, end, limit=100)
        if not candles:
            raise MarketDataError("No Bitget candles returned for the sample window")

        candle_rows = []
        for candle in candles:
            candle_rows.append(
                {
                    "timestamp_ms": int(candle[0]),
                    "timestamp_utc": datetime.fromtimestamp(
                        int(candle[0]) / 1000,
                        tz=timezone.utc,
                    ).isoformat(),
                    "open": candle[1],
                    "high": candle[2],
                    "low": candle[3],
                    "close": candle[4],
                    "base_volume": candle[5] if len(candle) > 5 else None,
                    "quote_volume": candle[6] if len(candle) > 6 else None,
                }
            )

        write_csv(output_dir / "bitget_usdjpyusdt_1m.csv", candle_rows)

        (output_dir / "bitget_contract_metadata.json").write_text(
            json.dumps(contract, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        report["providers"]["bitget_usdjpyusdt"] = {
            "status": "success",
            "symbol": contract.get("symbol"),
            "product_type": BITGET_PRODUCT_TYPE,
            "contract_metadata": contract,
            "candle_count": len(candle_rows),
            "first_timestamp_utc": candle_rows[0]["timestamp_utc"],
            "last_timestamp_utc": candle_rows[-1]["timestamp_utc"],
        }
    except Exception as exc:
        report["providers"]["bitget_usdjpyusdt"] = {
            "status": "failed",
            "error": str(exc),
        }

    (output_dir / "smoke_test_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    statuses = [
        provider["status"]
        for provider in report["providers"].values()
    ]
    if not statuses or any(status != "success" for status in statuses):
        raise MarketDataError(
            "One or more providers failed. Inspect smoke_test_report.json."
        )

    return report

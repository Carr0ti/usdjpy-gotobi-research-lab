"""Resilient public-data smoke tests for Dukascopy and Bitget."""

from __future__ import annotations

import csv
import json
import lzma
import struct
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any

import requests


BITGET_BASE = "https://api.bitget.com"
DUKASCOPY_BASE = "https://datafeed.dukascopy.com/datafeed"
BITGET_PRODUCT_TYPE = "USDT-FUTURES"
BITGET_SYMBOL = "USDJPYUSDT"
REQUEST_TIMEOUT = (10, 25)
MAX_RETRIES = 3
RETRYABLE_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}
USER_AGENT = "USDJPY-Gotobi-Research-Lab/0.2"


class MarketDataError(RuntimeError):
    """Raised when a market-data response is unavailable or invalid."""


def utc_timestamp(value: datetime) -> int:
    """Convert an aware datetime to Unix milliseconds."""
    if value.tzinfo is None:
        raise ValueError("Datetime must be timezone-aware")
    return int(value.astimezone(timezone.utc).timestamp() * 1000)


def _request_with_retries(
    url: str,
    params: dict[str, Any] | None = None,
) -> requests.Response:
    """Retry transient network and server errors with bounded backoff."""
    headers = {"User-Agent": USER_AGENT}
    last_error: Exception | None = None

    for attempt in range(MAX_RETRIES):
        try:
            response = requests.get(
                url,
                params=params,
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            )

            if response.status_code in RETRYABLE_STATUS_CODES:
                last_error = MarketDataError(
                    f"Temporary HTTP {response.status_code} from {response.url}"
                )
                if attempt + 1 < MAX_RETRIES:
                    time.sleep(1.5 * (2**attempt))
                    continue

            return response

        except requests.RequestException as exc:
            last_error = exc
            if attempt + 1 < MAX_RETRIES:
                time.sleep(1.5 * (2**attempt))

    raise MarketDataError(
        f"Request failed after {MAX_RETRIES} attempts: {url}. "
        f"Last error: {last_error}"
    ) from last_error


def decode_dukascopy_bi5(
    payload: bytes,
    hour_start: datetime,
    point_value: float = 1000.0,
) -> list[dict[str, Any]]:
    """Decode a Dukascopy hourly USDJPY BI5 tick file."""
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

        # The first field is milliseconds relative to the start of the hour.
        if milliseconds >= 3_600_000:
            continue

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
    response = _request_with_retries(url, params)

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
        if isinstance(candle, list) and len(candle) >= 5:
            normalized.append(candle)

    normalized.sort(key=lambda item: int(item[0]))
    return normalized


def fetch_dukascopy_hour(
    day: date,
    hour: int,
) -> tuple[list[dict[str, Any]], str]:
    """Fetch one hourly BI5 file. Return ticks and its request classification."""
    if not 0 <= hour <= 23:
        raise ValueError("hour must be between 0 and 23")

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

    response = _request_with_retries(url)

    if response.status_code == 404:
        return [], "not_found"

    response.raise_for_status()

    if not response.content:
        return [], "empty"

    ticks = decode_dukascopy_bi5(response.content, hour_start)
    if not ticks:
        return [], "empty"

    return ticks, "success"


def fetch_dukascopy_day(day: date) -> dict[str, Any]:
    """Fetch all 24 hourly files without discarding successful hours."""
    ticks: list[dict[str, Any]] = []
    hour_results: list[dict[str, Any]] = []

    for hour in range(24):
        try:
            hour_ticks, status = fetch_dukascopy_hour(day, hour)
            ticks.extend(hour_ticks)
            hour_results.append(
                {
                    "hour_utc": hour,
                    "status": status,
                    "tick_count": len(hour_ticks),
                }
            )
        except Exception as exc:
            hour_results.append(
                {
                    "hour_utc": hour,
                    "status": "failed",
                    "tick_count": 0,
                    "error": str(exc),
                }
            )

        # Keep requests spaced out, including after failed hours.
        time.sleep(0.15)

    ticks.sort(key=lambda item: item["timestamp_ms"])

    failed_hours = [
        item["hour_utc"]
        for item in hour_results
        if item["status"] == "failed"
    ]
    missing_hours = [
        item["hour_utc"]
        for item in hour_results
        if item["status"] in {"not_found", "empty"}
    ]

    return {
        "ticks": ticks,
        "hour_results": hour_results,
        "failed_hours": failed_hours,
        "missing_or_empty_hours": missing_hours,
        "successful_hours": sum(
            item["status"] == "success" for item in hour_results
        ),
    }


def _number(value: Any, field: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise MarketDataError(f"Invalid candle {field}: {value!r}") from exc

    if result != result or result in (float("inf"), float("-inf")):
        raise MarketDataError(f"Non-finite candle {field}: {value!r}")

    return result


def normalize_bitget_candles(
    candles: list[list[str]],
    start: datetime,
    end: datetime,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Validate candle values and summarize timestamp/volume quality."""
    start_ms = utc_timestamp(start)
    end_ms = utc_timestamp(end)
    rows: list[dict[str, Any]] = []
    seen_timestamps: set[int] = set()
    duplicate_timestamps: list[int] = []
    invalid_candles = 0

    for candle in candles:
        try:
            timestamp_ms = int(candle[0])
            if timestamp_ms < start_ms or timestamp_ms >= end_ms:
                continue

            open_price = _number(candle[1], "open")
            high_price = _number(candle[2], "high")
            low_price = _number(candle[3], "low")
            close_price = _number(candle[4], "close")
            base_volume = _number(candle[5], "base_volume") if len(candle) > 5 else 0.0
            quote_volume = _number(candle[6], "quote_volume") if len(candle) > 6 else 0.0

            if (
                min(open_price, high_price, low_price, close_price) <= 0
                or high_price < max(open_price, close_price, low_price)
                or low_price > min(open_price, close_price, high_price)
                or base_volume < 0
                or quote_volume < 0
            ):
                raise MarketDataError("Candle OHLC or volume relationship is invalid")

            if timestamp_ms in seen_timestamps:
                duplicate_timestamps.append(timestamp_ms)
                continue

            seen_timestamps.add(timestamp_ms)
            rows.append(
                {
                    "timestamp_ms": timestamp_ms,
                    "timestamp_utc": datetime.fromtimestamp(
                        timestamp_ms / 1000,
                        tz=timezone.utc,
                    ).isoformat(),
                    "open": open_price,
                    "high": high_price,
                    "low": low_price,
                    "close": close_price,
                    "base_volume": base_volume,
                    "quote_volume": quote_volume,
                    "zero_volume": base_volume == 0 and quote_volume == 0,
                }
            )
        except (IndexError, TypeError, ValueError, MarketDataError):
            invalid_candles += 1

    rows.sort(key=lambda item: item["timestamp_ms"])
    timestamps = [item["timestamp_ms"] for item in rows]
    gaps = []

    for previous, current in zip(timestamps, timestamps[1:]):
        difference = current - previous
        if difference > 60_000:
            gaps.append(
                {
                    "after_timestamp_ms": previous,
                    "before_timestamp_ms": current,
                    "missing_minutes": difference // 60_000 - 1,
                }
            )

    quality = {
        "returned_candle_count": len(candles),
        "valid_candle_count": len(rows),
        "invalid_candle_count": invalid_candles,
        "duplicate_timestamp_count": len(duplicate_timestamps),
        "duplicate_timestamps_ms": duplicate_timestamps,
        "zero_volume_candle_count": sum(row["zero_volume"] for row in rows),
        "nonzero_volume_candle_count": sum(not row["zero_volume"] for row in rows),
        "total_base_volume": sum(row["base_volume"] for row in rows),
        "total_quote_volume": sum(row["quote_volume"] for row in rows),
        "missing_intervals": gaps,
    }

    return rows, quality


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
    """Run both providers and preserve each provider's independent result."""
    output_dir.mkdir(parents=True, exist_ok=True)

    report: dict[str, Any] = {
        "test_date_utc": test_date.isoformat(),
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "paper_trading_only": True,
        "overall_status": "failed",
        "providers": {},
    }

    # Dukascopy: keep successful hours even if other hours fail.
    try:
        result = fetch_dukascopy_day(test_date)
        ticks = result["ticks"]

        if not ticks:
            raise MarketDataError(
                "No Dukascopy ticks were recovered. "
                f"Failed hours: {result['failed_hours']}; "
                f"missing/empty hours: {result['missing_or_empty_hours']}"
            )

        write_csv(output_dir / "dukascopy_usdjpy_ticks.csv", ticks)

        provider_status = (
            "partial_success" if result["failed_hours"] else "success"
        )

        report["providers"]["dukascopy"] = {
            "status": provider_status,
            "tick_count": len(ticks),
            "first_timestamp_utc": ticks[0]["timestamp_utc"],
            "last_timestamp_utc": ticks[-1]["timestamp_utc"],
            "first_bid": ticks[0]["bid"],
            "first_ask": ticks[0]["ask"],
            "successful_hours": result["successful_hours"],
            "failed_hours": result["failed_hours"],
            "missing_or_empty_hours": result["missing_or_empty_hours"],
            "hour_results": result["hour_results"],
        }
    except Exception as exc:
        report["providers"]["dukascopy"] = {
            "status": "failed",
            "error": str(exc),
        }

    # Bitget: contract metadata and one-hour candle sample.
    try:
        contract = fetch_bitget_usdjpy_contract()

        start = datetime.combine(
            test_date,
            dt_time(hour=12),
            tzinfo=timezone.utc,
        )
        end = start + timedelta(hours=1)

        candles = fetch_bitget_candles(start, end, limit=100)
        rows, quality = normalize_bitget_candles(candles, start, end)

        if not rows:
            raise MarketDataError(
                "No valid Bitget candles returned for the sample window. "
                f"Quality report: {quality}"
            )

        write_csv(output_dir / "bitget_usdjpyusdt_1m.csv", rows)

        (output_dir / "bitget_contract_metadata.json").write_text(
            json.dumps(contract, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        report["providers"]["bitget_usdjpyusdt"] = {
            "status": "success" if quality["invalid_candle_count"] == 0 else "partial_success",
            "symbol": contract.get("symbol"),
            "product_type": BITGET_PRODUCT_TYPE,
            "contract_metadata": contract,
            "candle_count": len(rows),
            "first_timestamp_utc": rows[0]["timestamp_utc"],
            "last_timestamp_utc": rows[-1]["timestamp_utc"],
            "quality": quality,
        }
    except Exception as exc:
        report["providers"]["bitget_usdjpyusdt"] = {
            "status": "failed",
            "error": str(exc),
        }

    statuses = [
        provider["status"]
        for provider in report["providers"].values()
    ]
    successful_count = sum(
        status in {"success", "partial_success"} for status in statuses
    )

    if successful_count == 0:
        report["overall_status"] = "failed"
    elif any(status != "success" for status in statuses):
        report["overall_status"] = "partial_success"
    else:
        report["overall_status"] = "success"

    (output_dir / "smoke_test_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    return report

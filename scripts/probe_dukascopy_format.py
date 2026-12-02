
"""Probe Dukascopy daily and hourly BI5 tick-file layouts.

This is a diagnostic only. It does not write to the historical SQLite
database or mark any market data as backtest eligible.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import math
import statistics
import struct
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any

import requests


BASE_URL = "https://datafeed.dukascopy.com/datafeed"
USER_AGENT = "USDJPY-Gotobi-Research-Lab/0.3"
RECORD = struct.Struct(">IIIff")
POINT_VALUE = 1000.0
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


def fetch_file(url: str) -> tuple[bytes, dict[str, Any]]:
    """Fetch one file with a small bounded retry policy."""
    headers = {"User-Agent": USER_AGENT}
    attempts = []

    for attempt in range(1, 3):
        try:
            response = requests.get(
                url,
                headers=headers,
                timeout=(15, 30),
            )

            attempts.append({
                "attempt": attempt,
                "http_status": response.status_code,
                "content_length": len(response.content),
            })

            if response.status_code in RETRYABLE_STATUS and attempt < 2:
                time.sleep(3 * attempt)
                continue

            if response.status_code == 404:
                return b"", {
                    "status": "not_found",
                    "attempts": attempts,
                }

            if response.status_code != 200:
                return b"", {
                    "status": "http_error",
                    "attempts": attempts,
                    "error": f"HTTP {response.status_code}",
                }

            if not response.content:
                return b"", {
                    "status": "empty",
                    "attempts": attempts,
                }

            return response.content, {
                "status": "downloaded",
                "attempts": attempts,
            }

        except requests.RequestException as exc:
            attempts.append({
                "attempt": attempt,
                "error": f"{type(exc).__name__}: {exc}",
            })

            if attempt < 2:
                time.sleep(3 * attempt)

    return b"", {
        "status": "request_failed",
        "attempts": attempts,
    }


def inspect_bi5(
    payload: bytes,
    trading_day: date,
    layout: str,
    hour: int | None = None,
) -> dict[str, Any]:
    """Inspect BI5 records without assuming the timestamp unit."""
    result: dict[str, Any] = {
        "layout_tested": layout,
        "compressed_bytes": len(payload),
        "record_size_bytes": RECORD.size,
        "point_value_tested": POINT_VALUE,
        "decoder_verified": False,
    }

    if not payload:
        result["inspection_status"] = "no_payload"
        return result

    try:
        raw = lzma.decompress(payload)
    except lzma.LZMAError as exc:
        result["inspection_status"] = "decompression_failed"
        result["error"] = str(exc)
        return result

    result["decompressed_bytes"] = len(raw)

    if len(raw) % RECORD.size:
        result["inspection_status"] = "invalid_record_length"
        result["remainder_bytes"] = len(raw) % RECORD.size
        return result

    if not raw:
        result["inspection_status"] = "empty_decompressed_payload"
        return result

    expected_max_offset = (
        86_400_000 if layout == "daily" else 3_600_000
    )

    offsets: list[int] = []
    bids: list[float] = []
    asks: list[float] = []
    volumes_valid = True
    crossed_or_invalid = 0
    nonmonotonic = 0
    previous_offset: int | None = None

    for position in range(0, len(raw), RECORD.size):
        offset, ask_raw, bid_raw, ask_volume, bid_volume = RECORD.unpack_from(
            raw, position
        )

        offsets.append(offset)

        if previous_offset is not None and offset < previous_offset:
            nonmonotonic += 1
        previous_offset = offset

        ask = ask_raw / POINT_VALUE
        bid = bid_raw / POINT_VALUE

        if (
            not math.isfinite(ask_volume)
            or not math.isfinite(bid_volume)
            or ask_volume < 0
            or bid_volume < 0
        ):
            volumes_valid = False

        if bid <= 0 or ask <= 0 or ask < bid:
            crossed_or_invalid += 1
        else:
            bids.append(bid)
            asks.append(ask)

    offset_in_range = all(
        0 <= offset < expected_max_offset for offset in offsets
    )

    day_start = datetime.combine(
        trading_day,
        dt_time.min,
        tzinfo=timezone.utc,
    )

    if layout == "hourly":
        if hour is None:
            raise ValueError("hour is required for hourly inspection")
        period_start = day_start + timedelta(hours=hour)
    else:
        period_start = day_start

    first_timestamp = period_start + timedelta(milliseconds=offsets[0])
    last_timestamp = period_start + timedelta(milliseconds=offsets[-1])

    median_bid = statistics.median(bids) if bids else None
    median_ask = statistics.median(asks) if asks else None
    median_mid = (
        (median_bid + median_ask) / 2
        if median_bid is not None and median_ask is not None
        else None
    )

    result.update({
        "inspection_status": "inspected",
        "record_count": len(offsets),
        "first_offset_ms": min(offsets),
        "last_offset_ms": max(offsets),
        "expected_max_offset_ms_exclusive": expected_max_offset,
        "all_offsets_in_expected_range": offset_in_range,
        "nonmonotonic_offset_count": nonmonotonic,
        "invalid_or_crossed_price_count": crossed_or_invalid,
        "volumes_finite_and_nonnegative": volumes_valid,
        "first_timestamp_utc": first_timestamp.isoformat(),
        "last_timestamp_utc": last_timestamp.isoformat(),
        "valid_price_record_count": len(bids),
        "median_bid": median_bid,
        "median_ask": median_ask,
        "median_mid": median_mid,
        "plausible_usdjpy_price_range": (
            median_mid is not None and 80 <= median_mid <= 250
        ),
    })

    result["structurally_plausible"] = bool(
        len(offsets) > 0
        and offset_in_range
        and nonmonotonic == 0
        and crossed_or_invalid == 0
        and volumes_valid
        and result["plausible_usdjpy_price_range"]
    )

    return result


def probe_one(
    name: str,
    url: str,
    output_dir: Path,
    trading_day: date,
    layout: str,
    hour: int | None = None,
) -> dict[str, Any]:
    """Download and inspect one candidate BI5 file."""
    payload, fetch_info = fetch_file(url)

    item: dict[str, Any] = {
        "name": name,
        "url": url,
        "fetch": fetch_info,
    }

    if payload:
        raw_path = output_dir / f"{name}.bi5"
        raw_path.write_bytes(payload)

        item["raw_file"] = str(raw_path)
        item["sha256"] = hashlib.sha256(payload).hexdigest()

        item["inspection"] = inspect_bi5(
            payload,
            trading_day,
            layout,
            hour,
        )

    return item


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--date",
        default="2026-11-30",
        help="UTC date to probe, YYYY-MM-DD",
    )
    parser.add_argument(
        "--hour",
        type=int,
        default=12,
        help="UTC hour to probe in the hourly layout",
    )
    parser.add_argument(
        "--output-dir",
        default="data/dukascopy_probe",
        help="Directory for raw files and JSON report",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    trading_day = date.fromisoformat(args.date)

    if not 0 <= args.hour <= 23:
        raise SystemExit("--hour must be between 0 and 23")

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    year = trading_day.year
    month_zero_indexed = trading_day.month - 1
    day_number = trading_day.day

    daily_url = (
        f"{BASE_URL}/USDJPY/{year}/"
        f"{month_zero_indexed:02d}/"
        f"{day_number:02d}_ticks.bi5"
    )

    hourly_url = (
        f"{BASE_URL}/USDJPY/{year}/"
        f"{month_zero_indexed:02d}/"
        f"{day_number:02d}/"
        f"{args.hour:02d}h_ticks.bi5"
    )

    report = {
        "probe_date_utc": trading_day.isoformat(),
        "hourly_sample": args.hour,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "purpose": "Dukascopy BI5 format diagnostic only",
        "backtest_eligible": False,
        "probes": [],
    }

    report["probes"].append(
        probe_one(
            "daily_candidate",
            daily_url,
            output_dir,
            trading_day,
            "daily",
        )
    )

    report["probes"].append(
        probe_one(
            "hourly_candidate",
            hourly_url,
            output_dir,
            trading_day,
            "hourly",
            args.hour,
        )
    )

    report_path = output_dir / "dukascopy_format_probe.json"
    report_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print(f"Probe date: {trading_day}")
    for item in report["probes"]:
        inspection = item.get("inspection", {})
        print(
            f"{item['name']}: "
            f"{item['fetch']['status']} | "
            f"bytes={item['fetch'].get('attempts', [{}])[-1].get('content_length', 0)} "
            f"| records={inspection.get('record_count', 0)} "
            f"| plausible={inspection.get('structurally_plausible', False)}"
        )

    print(f"Report: {report_path}")
    print("Diagnostic only: no data has been approved for backtesting.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

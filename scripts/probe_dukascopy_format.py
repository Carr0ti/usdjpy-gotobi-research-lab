
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import math
import struct
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any

import requests


BASE_URL = "https://datafeed.dukascopy.com/datafeed"
RECORD = struct.Struct(">IIIff")
POINT_VALUE = 1000.0
RETRYABLE_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}
RETRY_DELAYS_SECONDS = (5, 15, 30, 45)
USER_AGENT = (
    "Mozilla/5.0 (compatible; USDJPY-Gotobi-Research-Lab/1.0; "
    "+https://github.com/Carr0ti/usdjpy-gotobi-research-lab)"
)


def utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def response_body_preview(response: requests.Response | None) -> str | None:
    if response is None:
        return None

    content = response.content[:4000]
    encoding = response.encoding or "utf-8"
    return content.decode(encoding, errors="replace")


def fetch_file(url: str) -> dict[str, Any]:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Connection": "close",
        }
    )

    attempts: list[dict[str, Any]] = []
    last_response: requests.Response | None = None
    last_error: str | None = None

    for attempt_number in range(1, len(RETRY_DELAYS_SECONDS) + 2):
        started = time.monotonic()

        try:
            response = session.get(
                url,
                timeout=(20, 45),
                allow_redirects=True,
            )
            elapsed = round(time.monotonic() - started, 3)
            last_response = response

            attempts.append(
                {
                    "attempt": attempt_number,
                    "status_code": response.status_code,
                    "elapsed_seconds": elapsed,
                    "content_length": len(response.content),
                    "final_url": response.url,
                    "content_type": response.headers.get("Content-Type"),
                    "server": response.headers.get("Server"),
                    "date": response.headers.get("Date"),
                }
            )

            if response.status_code == 200 and response.content:
                return {
                    "status": "downloaded",
                    "url": url,
                    "http_status": response.status_code,
                    "bytes": len(response.content),
                    "content_type": response.headers.get("Content-Type"),
                    "response_headers": dict(response.headers),
                    "body_preview": response_body_preview(response),
                    "attempts": attempts,
                    "payload": response.content,
                }

            if response.status_code not in RETRYABLE_STATUS_CODES:
                break

        except requests.RequestException as exc:
            elapsed = round(time.monotonic() - started, 3)
            last_error = f"{type(exc).__name__}: {exc}"
            attempts.append(
                {
                    "attempt": attempt_number,
                    "error": last_error,
                    "elapsed_seconds": elapsed,
                }
            )

        if attempt_number <= len(RETRY_DELAYS_SECONDS):
            time.sleep(RETRY_DELAYS_SECONDS[attempt_number - 1])

    if last_response is not None:
        status_code = last_response.status_code
        status = (
            "http_error"
            if status_code not in RETRYABLE_STATUS_CODES
            else "retry_exhausted"
        )
        return {
            "status": status,
            "url": url,
            "http_status": status_code,
            "bytes": len(last_response.content),
            "content_type": last_response.headers.get("Content-Type"),
            "response_headers": dict(last_response.headers),
            "body_preview": response_body_preview(last_response),
            "attempts": attempts,
        }

    return {
        "status": "request_failed",
        "url": url,
        "error": last_error or "Unknown request failure",
        "attempts": attempts,
    }


def inspect_bi5(
    payload: bytes,
    trading_day: date,
    layout: str,
    hour: int | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "layout": layout,
        "compressed_bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }

    try:
        raw = lzma.decompress(payload)
    except (lzma.LZMAError, EOFError, ValueError) as exc:
        result.update(
            {
                "decode_status": "lzma_decompression_failed",
                "decode_error": f"{type(exc).__name__}: {exc}",
            }
        )
        return result

    result["decompressed_bytes"] = len(raw)

    if not raw:
        result["decode_status"] = "empty_decompressed_payload"
        return result

    if len(raw) % RECORD.size != 0:
        result.update(
            {
                "decode_status": "invalid_record_length",
                "record_size": RECORD.size,
                "remainder_bytes": len(raw) % RECORD.size,
            }
        )
        return result

    record_count = len(raw) // RECORD.size
    result["record_count"] = record_count

    offsets: list[int] = []
    bids: list[float] = []
    asks: list[float] = []
    invalid_prices = 0
    crossed_quotes = 0
    invalid_volumes = 0

    for offset in range(0, len(raw), RECORD.size):
        timestamp_ms, ask_int, bid_int, ask_volume, bid_volume = (
            RECORD.unpack_from(raw, offset)
        )

        offsets.append(timestamp_ms)

        ask = ask_int / POINT_VALUE
        bid = bid_int / POINT_VALUE

        if (
            not math.isfinite(ask)
            or not math.isfinite(bid)
            or ask <= 0
            or bid <= 0
        ):
            invalid_prices += 1
        else:
            asks.append(ask)
            bids.append(bid)
            if bid > ask:
                crossed_quotes += 1

        if (
            not math.isfinite(ask_volume)
            or not math.isfinite(bid_volume)
            or ask_volume < 0
            or bid_volume < 0
        ):
            invalid_volumes += 1

    if layout == "daily":
        max_offset = 86_400_000
        period_start = datetime(
            trading_day.year,
            trading_day.month,
            trading_day.day,
            tzinfo=timezone.utc,
        )
    else:
        if hour is None:
            raise ValueError("hour is required for hourly layout")
        max_offset = 3_600_000
        period_start = datetime(
            trading_day.year,
            trading_day.month,
            trading_day.day,
            hour,
            tzinfo=timezone.utc,
        )

    out_of_range_offsets = sum(
        value < 0 or value >= max_offset for value in offsets
    )
    non_monotonic_offsets = sum(
        current < previous
        for previous, current in zip(offsets, offsets[1:])
    )

    result.update(
        {
            "decode_status": "decoded",
            "record_size": RECORD.size,
            "first_offset_ms": offsets[0],
            "last_offset_ms": offsets[-1],
            "minimum_offset_ms": min(offsets),
            "maximum_offset_ms": max(offsets),
            "out_of_range_offsets": out_of_range_offsets,
            "non_monotonic_offsets": non_monotonic_offsets,
            "invalid_prices": invalid_prices,
            "crossed_quotes": crossed_quotes,
            "invalid_volumes": invalid_volumes,
        }
    )

    if bids and asks:
        midpoints = [
            (bid + ask) / 2
            for bid, ask in zip(bids, asks)
        ]
        spreads = [
            ask - bid
            for bid, ask in zip(bids, asks)
        ]

        first_timestamp = period_start + timedelta(
            milliseconds=offsets[0]
        )
        last_timestamp = period_start + timedelta(
            milliseconds=offsets[-1]
        )

        result.update(
            {
                "first_timestamp_utc": utc_iso(first_timestamp),
                "last_timestamp_utc": utc_iso(last_timestamp),
                "median_bid": median(bids),
                "median_ask": median(asks),
                "median_mid": median(midpoints),
                "median_spread": median(spreads),
                "price_range_plausible_usdjpy": (
                    80 <= median(midpoints) <= 250
                ),
            }
        )

    structurally_valid = (
        record_count > 0
        and out_of_range_offsets == 0
        and invalid_prices == 0
        and crossed_quotes == 0
        and invalid_volumes == 0
    )

    result["structurally_valid"] = structurally_valid
    result["timestamp_ordered"] = non_monotonic_offsets == 0
    result["timestamp_layout_plausible"] = (
        structurally_valid
        and non_monotonic_offsets == 0
    )

    return result


def probe_one(
    trading_day: date,
    layout: str,
    output_dir: Path,
    hour: int | None = None,
) -> dict[str, Any]:
    year = trading_day.year
    month_zero_based = trading_day.month - 1
    day_text = f"{trading_day.day:02d}"

    if layout == "daily":
        relative_path = (
            f"USDJPY/{year}/{month_zero_based:02d}/"
            f"{day_text}_ticks.bi5"
        )
    elif layout == "hourly":
        if hour is None or not 0 <= hour <= 23:
            raise ValueError("hour must be between 0 and 23")
        relative_path = (
            f"USDJPY/{year}/{month_zero_based:02d}/"
            f"{day_text}/{hour:02d}h_ticks.bi5"
        )
    else:
        raise ValueError(f"Unsupported layout: {layout}")

    url = f"{BASE_URL}/{relative_path}"
    fetched = fetch_file(url)

    result: dict[str, Any] = {
        "layout": layout,
        "url": url,
        "download_status": fetched["status"],
        "http_status": fetched.get("http_status"),
        "bytes": fetched.get("bytes", 0),
        "content_type": fetched.get("content_type"),
        "response_headers": fetched.get("response_headers"),
        "body_preview": fetched.get("body_preview"),
        "error": fetched.get("error"),
        "attempts": fetched.get("attempts", []),
    }

    payload = fetched.get("payload")
    if payload is None:
        return result

    output_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{trading_day.isoformat()}_{layout}"
    if hour is not None:
        filename += f"_{hour:02d}h"
    raw_path = output_dir / f"{filename}.bi5"
    raw_path.write_bytes(payload)

    result["saved_file"] = str(raw_path)
    result["sha256"] = hashlib.sha256(payload).hexdigest()

    inspection = inspect_bi5(
        payload=payload,
        trading_day=trading_day,
        layout=layout,
        hour=hour,
    )
    result["inspection"] = inspection

    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Probe Dukascopy daily and hourly BI5 file formats."
    )
    parser.add_argument(
        "--date",
        default="2026-11-27",
        help="UTC trading date in YYYY-MM-DD format",
    )
    parser.add_argument(
        "--hour",
        type=int,
        default=12,
        help="UTC hour for the hourly file (0-23)",
    )
    parser.add_argument(
        "--output-dir",
        default="data/dukascopy_probe",
    )
    args = parser.parse_args()

    trading_day = date.fromisoformat(args.date)
    if not 0 <= args.hour <= 23:
        parser.error("--hour must be between 0 and 23")

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"Probe date: {trading_day.isoformat()} UTC")
    print(f"Hourly sample: {args.hour:02d}:00 UTC")
    print("Testing daily and hourly BI5 endpoints independently.")

    results = [
        probe_one(
            trading_day=trading_day,
            layout="daily",
            output_dir=output_dir,
        ),
        probe_one(
            trading_day=trading_day,
            layout="hourly",
            output_dir=output_dir,
            hour=args.hour,
        ),
    ]

    report = {
        "probe_date": trading_day.isoformat(),
        "probe_hour_utc": args.hour,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "record_format": ">IIIff",
        "record_size_bytes": RECORD.size,
        "price_point_divisor_tested": POINT_VALUE,
        "results": results,
        "conclusion": (
            "At least one endpoint returned downloadable bytes."
            if any(item["download_status"] == "downloaded" for item in results)
            else "Neither endpoint returned downloadable BI5 bytes."
        ),
        "decoder_verified": False,
        "warning": (
            "A successful download is not sufficient to verify the decoder. "
            "Inspect record structure, timestamp offsets, price scale, and "
            "market-price plausibility before using data in research."
        ),
    }

    report_path = output_dir / "dukascopy_format_probe.json"
    report_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    for item in results:
        print(
            f"{item['layout']}: "
            f"status={item['download_status']}, "
            f"http={item.get('http_status')}, "
            f"bytes={item.get('bytes', 0)}"
        )
        if "inspection" in item:
            inspection = item["inspection"]
            print(
                f"  decode={inspection.get('decode_status')}, "
                f"records={inspection.get('record_count', 0)}, "
                f"timestamp_plausible="
                f"{inspection.get('timestamp_layout_plausible', False)}"
            )
        if item.get("body_preview"):
            print(f"  response preview: {item['body_preview'][:300]}")

    print(f"Report written to: {report_path}")
    print("This diagnostic does not verify or change the production decoder.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

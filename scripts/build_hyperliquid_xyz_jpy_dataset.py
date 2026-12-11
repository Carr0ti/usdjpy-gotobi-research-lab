
#!/usr/bin/env python3
"""
Build a consolidated, source-preserving Hyperliquid XYZ:JPY dataset.

READ-ONLY:
- No private keys.
- No trading orders.
- No paid services.
- No AWS.

Sources:
- Hydromancer/hyperliquid-reservoir on Hugging Face.
- Hyperliquid public candleSnapshot API.

Hyperliquid candles are collected in pages of at most 4,999 expected
timestamps per request to stay below the API's 5,000-candle limit.

Missing candles are never fabricated.
"""

from __future__ import annotations

import csv
import json
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import duckdb
import requests


DATASET = "Hydromancer/hyperliquid-reservoir"
HF_API = "https://huggingface.co/api/datasets"
HF_FILES = "https://huggingface.co/datasets"
HL_INFO = "https://api.hyperliquid.xyz/info"

COIN = "xyz:JPY"
DEX = "xyz"
ASSET_CLASS = "perp"

START_DATE = "2026-09-12"
END_DATE_EXCLUSIVE = "2026-12-12"
HF_END_DATE_EXCLUSIVE = "2026-11-18"

MAX_CANDLES = 5000
PAGE_SIZE = MAX_CANDLES - 1
REQUEST_RETRIES = 5

OUTPUT = Path("artifacts/hyperliquid_xyz_jpy_dataset")
OUTPUT.mkdir(parents=True, exist_ok=True)

INTERVAL_MS = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
}

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "Carr0ti-USDJPY-Research-Lab/2.0"
})


def utc_now_ms() -> int:
    return int(time.time() * 1000)


def iso_ms(value):
    if value is None:
        return None

    return datetime.fromtimestamp(
        int(value) / 1000,
        tz=timezone.utc
    ).isoformat()


def date_to_ms(value: str) -> int:
    return int(
        datetime.fromisoformat(
            value + "T00:00:00+00:00"
        ).timestamp() * 1000
    )


def request_json(method, url, **kwargs):
    last_error = None

    for attempt in range(REQUEST_RETRIES):
        try:
            response = SESSION.request(
                method,
                url,
                timeout=90,
                **kwargs
            )

            if response.status_code in (
                429, 500, 502, 503, 504
            ):
                last_error = RuntimeError(
                    f"HTTP {response.status_code}: "
                    f"{response.text[:300]}"
                )

                wait = min(2 ** attempt, 30)
                print(
                    f"Temporary HTTP {response.status_code}; "
                    f"retrying in {wait}s",
                    flush=True
                )
                time.sleep(wait)
                continue

            response.raise_for_status()
            return response.json()

        except Exception as exc:
            last_error = exc

            if attempt < REQUEST_RETRIES - 1:
                time.sleep(min(2 ** attempt, 30))

    raise RuntimeError(
        f"Request failed after retries: {last_error}"
    )


def get_json(url, params=None):
    return request_json(
        "GET",
        url,
        params=params
    )


def post_hyperliquid(payload):
    return request_json(
        "POST",
        HL_INFO,
        json=payload
    )


def list_hf_files():
    """Find the daily candles_1m Parquet files."""

    url = f"{HF_API}/{DATASET}/tree/main/candles_1m"

    data = get_json(
        url,
        params={
            "recursive": "true",
            "expand": "false",
            "limit": 1000
        }
    )

    files = {}

    for item in data:
        path = item.get("path", "")

        if not path.endswith(".parquet"):
            continue

        match = re.search(
            r"(20\d{2}-\d{2}-\d{2})",
            Path(path).name
        )

        if not match:
            continue

        day = match.group(1)

        if START_DATE <= day < HF_END_DATE_EXCLUSIVE:
            files[day] = {
                "path": path,
                "size_bytes": int(item.get("size", 0))
            }

    return dict(sorted(files.items()))


def hf_resolve_url(path):
    encoded = "/".join(
        quote(part, safe="")
        for part in path.split("/")
    )

    return (
        f"{HF_FILES}/{DATASET}/resolve/main/{encoded}"
    )


def to_epoch_ms(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)

        return int(value.timestamp() * 1000)

    if isinstance(value, (int, float)):
        return (
            int(value * 1000)
            if value < 10**11
            else int(value)
        )

    raise TypeError(
        f"Unsupported timestamp value: {value!r}"
    )


def load_hf_candles(files):
    """Read public Hugging Face Parquet files using HTTP range requests."""

    connection = duckdb.connect(database=":memory:")
    connection.execute("INSTALL httpfs")
    connection.execute("LOAD httpfs")
    connection.execute("SET enable_progress_bar = false")

    candles = {}

    for index, (day, item) in enumerate(
        files.items(),
        start=1
    ):
        url = hf_resolve_url(item["path"])

        print(
            f"HF [{index}/{len(files)}] {day}",
            flush=True
        )

        rows = connection.execute(
            """
            SELECT
                minute,
                open,
                high,
                low,
                close,
                volume
            FROM read_parquet(?)
            WHERE coin = ?
              AND dex = ?
              AND asset_class = ?
            ORDER BY minute
            """,
            [url, COIN, DEX, ASSET_CLASS]
        ).fetchall()

        for row in rows:
            timestamp = to_epoch_ms(row[0])

            candles[timestamp] = {
                "timestamp": timestamp,
                "datetime_utc": iso_ms(timestamp),
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
                "volume": float(row[5]),
                "source": "huggingface"
            }

    connection.close()

    return candles


def expected_candle_times(interval, start_ms, end_ms):
    """Generate aligned candle-open timestamps in the requested window."""

    step = INTERVAL_MS[interval]

    first = (
        (start_ms + step - 1) // step
    ) * step

    last = (end_ms // step) * step

    if first > last:
        return []

    return list(range(first, last + 1, step))


def load_hyperliquid_candles(interval, start_ms, end_ms):
    """
    Paginate candleSnapshot requests.

    Each page requests no more than 4,999 expected candle timestamps.
    Returned candles are deduplicated by their opening timestamp.
    """

    expected = expected_candle_times(
        interval,
        start_ms,
        end_ms
    )

    if not expected:
        return {}, {
            "pages": 0,
            "expected_count": 0,
            "missing_count": 0,
            "errors": []
        }

    total_pages = (
        len(expected) + PAGE_SIZE - 1
    ) // PAGE_SIZE

    by_timestamp = {}
    errors = []
    cap_warnings = []

    print(
        f"Fetching Hyperliquid {interval}: "
        f"{len(expected)} expected timestamps "
        f"across {total_pages} pages",
        flush=True
    )

    for page_index in range(total_pages):
        first_index = page_index * PAGE_SIZE
        last_index = min(
            first_index + PAGE_SIZE,
            len(expected)
        ) - 1

        page_start = expected[first_index]
        page_end = expected[last_index]

        payload = {
            "type": "candleSnapshot",
            "req": {
                "coin": COIN,
                "interval": interval,
                "startTime": page_start,
                "endTime": page_end
            }
        }

        try:
            batch = post_hyperliquid(payload)

            if not isinstance(batch, list):
                raise RuntimeError(
                    "API returned a non-list response"
                )

            if len(batch) >= MAX_CANDLES:
                cap_warnings.append(
                    f"Page {page_index + 1} returned "
                    f"{len(batch)} candles; possible cap."
                )

            accepted = 0

            for item in batch:
                if not isinstance(item, dict):
                    continue

                timestamp = item.get("t")

                if not isinstance(timestamp, (int, float)):
                    continue

                timestamp = int(timestamp)

                if not (
                    page_start <= timestamp <= page_end
                ):
                    continue

                by_timestamp[timestamp] = {
                    "timestamp": timestamp,
                    "datetime_utc": iso_ms(timestamp),
                    "open": float(item["o"]),
                    "high": float(item["h"]),
                    "low": float(item["l"]),
                    "close": float(item["c"]),
                    "volume": float(item["v"]),
                    "source": "hyperliquid",
                    "trade_count": item.get("n")
                }

                accepted += 1

            print(
                f"  {interval} page "
                f"{page_index + 1}/{total_pages}: "
                f"{len(batch)} returned, "
                f"{accepted} accepted",
                flush=True
            )

        except Exception as exc:
            message = (
                f"{interval} page {page_index + 1}: {exc}"
            )
            errors.append(message)

            print(
                f"WARNING: {message}",
                flush=True
            )

        if page_index < total_pages - 1:
            time.sleep(0.20)

    returned_times = set(by_timestamp)

    missing_count = sum(
        1 for timestamp in expected
        if timestamp not in returned_times
    )

    result = {
        "pages": total_pages,
        "expected_count": len(expected),
        "returned_count": len(by_timestamp),
        "missing_count": missing_count,
        "first_returned": (
            iso_ms(min(by_timestamp))
            if by_timestamp else None
        ),
        "last_returned": (
            iso_ms(max(by_timestamp))
            if by_timestamp else None
        ),
        "cap_warnings": cap_warnings,
        "errors": errors,
    }

    return by_timestamp, result


def write_csv(path, rows):
    fields = [
        "timestamp",
        "datetime_utc",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "source"
    ]

    if any("trade_count" in row for row in rows):
        fields.append("trade_count")

    with path.open(
        "w",
        newline="",
        encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=fields
        )

        writer.writeheader()

        for row in rows:
            writer.writerow({
                key: row.get(key)
                for key in fields
            })


def write_parquet_from_csv(csv_path, parquet_path):
    connection = duckdb.connect(database=":memory:")

    escaped_csv = (
        str(csv_path.resolve()).replace("'", "''")
    )

    escaped_parquet = (
        str(parquet_path.resolve()).replace("'", "''")
    )

    connection.execute(
        f"""
        COPY (
            SELECT *
            FROM read_csv_auto(
                '{escaped_csv}',
                header=true
            )
            ORDER BY timestamp
        )
        TO '{escaped_parquet}'
        (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )

    connection.close()


def build_derived_candles(one_minute_rows, minutes):
    """Aggregate only complete, consecutive 1m groups."""

    step_ms = minutes * 60_000
    buckets = defaultdict(list)

    for row in one_minute_rows:
        bucket = (
            row["timestamp"] // step_ms
        ) * step_ms

        buckets[bucket].append(row)

    output = []

    for bucket, rows in sorted(buckets.items()):
        rows.sort(
            key=lambda row: row["timestamp"]
        )

        if len(rows) != minutes:
            continue

        expected = [
            bucket + index * 60_000
            for index in range(minutes)
        ]

        actual = [
            row["timestamp"]
            for row in rows
        ]

        if actual != expected:
            continue

        output.append({
            "timestamp": bucket,
            "datetime_utc": iso_ms(bucket),
            "open": rows[0]["open"],
            "high": max(
                row["high"] for row in rows
            ),
            "low": min(
                row["low"] for row in rows
            ),
            "close": rows[-1]["close"],
            "volume": sum(
                row["volume"] for row in rows
            ),
            "source": "derived_from_complete_1m"
        })

    return output


def gap_report(rows, start_ms, end_ms):
    """
    Summarize missing timestamps without generating enormous reports.

    Includes leading/trailing gaps and a sample of internal gaps.
    """

    timestamps = sorted(
        row["timestamp"] for row in rows
    )

    if not timestamps:
        return {
            "rows": 0,
            "first": None,
            "last": None,
            "missing_expected_timestamps": None,
            "gap_count": 0,
            "largest_gap_minutes": None,
            "gap_samples": []
        }

    expected = expected_candle_times(
        "1m",
        start_ms,
        end_ms - 1
    )

    present = set(timestamps)

    missing_count = sum(
        1 for timestamp in expected
        if timestamp not in present
    )

    gaps = []

    previous = None

    for current in timestamps:
        if previous is not None:
            difference = current - previous

            if difference > 60_000:
                gaps.append({
                    "after": iso_ms(previous),
                    "before": iso_ms(current),
                    "missing_minutes": (
                        difference // 60_000 - 1
                    )
                })

        previous = current

    leading_missing = max(
        0,
        (timestamps[0] - expected[0]) // 60_000
    )

    trailing_missing = max(
        0,
        (expected[-1] - timestamps[-1]) // 60_000
    )

    largest_gaps = sorted(
        gaps,
        key=lambda item: item["missing_minutes"],
        reverse=True
    )[:20]

    return {
        "rows": len(rows),
        "first": iso_ms(timestamps[0]),
        "last": iso_ms(timestamps[-1]),
        "expected_timestamps_in_window": len(expected),
        "missing_expected_timestamps": missing_count,
        "leading_missing_minutes": leading_missing,
        "trailing_missing_minutes": trailing_missing,
        "internal_gap_count": len(gaps),
        "largest_gap_minutes": max(
            (
                item["missing_minutes"]
                for item in gaps
            ),
            default=0
        ),
        "largest_gap_samples": largest_gaps
    }


def main():
    start_ms = date_to_ms(START_DATE)
    end_ms = date_to_ms(END_DATE_EXCLUSIVE)

    now = utc_now_ms()

    request_start = max(
        start_ms,
        now - 90 * 86_400_000
    )

    request_end = min(
        end_ms - 1,
        now
    )

    report = {
        "market": COIN,
        "venue": DEX,
        "asset_class": ASSET_CLASS,
        "research_window_start_utc": iso_ms(start_ms),
        "research_window_end_exclusive_utc": iso_ms(end_ms),
        "actual_api_request_start_utc": iso_ms(request_start),
        "actual_api_request_end_utc": iso_ms(request_end),
        "built_at_utc": iso_ms(now),
        "read_only": True,
        "paid_services_used": False,
        "aws_used": False,
        "private_keys_used": False,
        "trading_orders_sent": False
    }

    print("1. Listing Hugging Face daily files...")

    files = list_hf_files()

    total_size = sum(
        item["size_bytes"]
        for item in files.values()
    )

    report["huggingface"] = {
        "dataset": DATASET,
        "license": "CC BY 4.0",
        "daily_files_found": len(files),
        "listed_file_size_bytes": total_size,
        "listed_file_size_gib": round(
            total_size / (1024 ** 3),
            3
        )
    }

    if not files:
        raise RuntimeError(
            "No Hugging Face daily candle files found."
        )

    if total_size > 3 * 1024**3:
        raise RuntimeError(
            "Hugging Face files exceed the 3 GiB safety limit."
        )

    print("2. Reading historical Hugging Face candles...")

    hf_candles = load_hf_candles(files)

    print(
        f"Hugging Face matching candles: "
        f"{len(hf_candles)}",
        flush=True
    )

    print(
        "3. Fetching paginated Hyperliquid candles..."
    )

    hl_1m, hl_1m_report = load_hyperliquid_candles(
        "1m",
        request_start,
        request_end
    )

    hl_15m, hl_15m_report = load_hyperliquid_candles(
        "15m",
        request_start,
        request_end
    )

    # Hyperliquid takes priority at duplicate timestamps.
    merged = dict(hf_candles)
    merged.update(hl_1m)

    one_minute_rows = [
        merged[key]
        for key in sorted(merged)
        if start_ms <= key < end_ms
    ]

    native_15m_rows = [
        hl_15m[key]
        for key in sorted(hl_15m)
        if start_ms <= key < end_ms
    ]

    print("4. Building derived intervals...")

    derived = {
        "3m": build_derived_candles(
            one_minute_rows,
            3
        ),
        "5m": build_derived_candles(
            one_minute_rows,
            5
        ),
        "15m": build_derived_candles(
            one_minute_rows,
            15
        )
    }

    outputs = {
        "candles_1m": one_minute_rows,
        "candles_15m_native_hyperliquid": native_15m_rows,
        "candles_3m_derived": derived["3m"],
        "candles_5m_derived": derived["5m"],
        "candles_15m_derived": derived["15m"]
    }

    print("5. Writing CSV and Parquet files...")

    for name, rows in outputs.items():
        csv_path = OUTPUT / f"{name}.csv"
        parquet_path = OUTPUT / f"{name}.parquet"

        write_csv(csv_path, rows)
        write_parquet_from_csv(
            csv_path,
            parquet_path
        )

        print(
            f"{name}: {len(rows)} rows",
            flush=True
        )

    source_counts = defaultdict(int)

    for row in one_minute_rows:
        source_counts[row["source"]] += 1

    report["hyperliquid"] = {
        "1m": hl_1m_report,
        "15m_native": hl_15m_report,
        "pagination_page_size": PAGE_SIZE,
        "api_candle_limit_assumed": MAX_CANDLES
    }

    report["merged_1m"] = gap_report(
        one_minute_rows,
        start_ms,
        end_ms
    )

    report["merged_1m_source_counts"] = dict(
        source_counts
    )

    report["derived_complete_candles"] = {
        interval: len(rows)
        for interval, rows in derived.items()
    }

    report["outputs"] = {
        name: {
            "rows": len(rows),
            "csv": f"{name}.csv",
            "parquet": f"{name}.parquet"
        }
        for name, rows in outputs.items()
    }

    report["data_rules"] = [
        "No synthetic candles are created.",
        "Missing minutes remain missing.",
        "Hyperliquid replaces Hugging Face rows only at duplicate timestamps.",
        "Hyperliquid candleSnapshot requests are paginated.",
        "Each Hyperliquid page requests no more than 4,999 expected timestamps.",
        "Derived 3m, 5m and 15m candles require every constituent 1m candle.",
        "Native Hyperliquid 15m candles are kept in a separate file.",
        "Hugging Face and Hyperliquid sources are identified per row.",
        "API gaps and failed pages are reported."
    ]

    report_path = OUTPUT / "dataset_report.json"

    report_path.write_text(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False
        ),
        encoding="utf-8"
    )

    print(
        "\n========== DATASET BUILD COMPLETE =========="
    )

    print(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False
        )
    )

    print(
        f"\nFiles saved in: {OUTPUT.resolve()}"
    )


if __name__ == "__main__":
    main()


#!/usr/bin/env python3
"""Build a source-preserving XYZ:JPY historical dataset.

Read-only. No orders, private keys, paid services, or AWS.
Hugging Face supplies historical 1m candles.
Hyperliquid supplies the recent 1m and native 15m candles available
through its public candleSnapshot endpoint.

Missing minutes are never fabricated.
"""

from __future__ import annotations

import csv
import json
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

# Fixed research window for this build.
START_DATE = "2026-09-12"
END_DATE_EXCLUSIVE = "2026-12-12"

HF_END_DATE_EXCLUSIVE = "2026-11-18"

OUTPUT = Path("artifacts/hyperliquid_xyz_jpy_dataset")
OUTPUT.mkdir(parents=True, exist_ok=True)

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "Carr0ti-USDJPY-Research-Lab/1.0"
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


def get_json(url, params=None):
    last_error = None

    for attempt in range(4):
        try:
            response = SESSION.get(
                url,
                params=params,
                timeout=90
            )

            if response.status_code in (429, 500, 502, 503, 504):
                last_error = RuntimeError(
                    f"HTTP {response.status_code}: "
                    f"{response.text[:500]}"
                )
                time.sleep(2 * (attempt + 1))
                continue

            response.raise_for_status()
            return response.json()

        except Exception as exc:
            last_error = exc
            time.sleep(2 * (attempt + 1))

    raise RuntimeError(f"Request failed: {last_error}")


def post_hyperliquid(payload):
    response = SESSION.post(
        HL_INFO,
        json=payload,
        timeout=45
    )
    response.raise_for_status()
    return response.json()


def list_hf_files():
    """Find the daily candles_1m Parquet files."""

    url = f"{HF_API}/{DATASET}/tree/main/candles_1m"

    data = get_json(
        url,
        {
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

        name = Path(path).name

        # Expected filename contains YYYY-MM-DD.
        import re
        match = re.search(r"(20\d{2}-\d{2}-\d{2})", name)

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
    return f"{HF_FILES}/{DATASET}/resolve/main/{encoded}"


def to_epoch_ms(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return int(value.timestamp() * 1000)

    if isinstance(value, (int, float)):
        # Handle either seconds or milliseconds.
        return int(value * 1000) if value < 10**11 else int(value)

    raise TypeError(f"Unsupported timestamp value: {value!r}")


def load_hf_candles(files):
    """Read actual public Parquet files through HTTP range requests."""

    connection = duckdb.connect(database=":memory:")
    connection.execute("INSTALL httpfs")
    connection.execute("LOAD httpfs")
    connection.execute("SET enable_progress_bar = false")

    candles = {}

    for index, (day, item) in enumerate(files.items(), start=1):
        url = hf_resolve_url(item["path"])
        print(f"HF [{index}/{len(files)}] {day}", flush=True)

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


def load_hyperliquid_candles(interval, start_ms, end_ms):
    """Fetch the public candleSnapshot response."""

    print(f"Fetching Hyperliquid {interval} candles...", flush=True)

    result = post_hyperliquid({
        "type": "candleSnapshot",
        "req": {
            "coin": COIN,
            "interval": interval,
            "startTime": start_ms,
            "endTime": end_ms
        }
    })

    if not isinstance(result, list):
        raise RuntimeError(
            f"Unexpected Hyperliquid {interval} response"
        )

    candles = {}

    for item in result:
        timestamp = int(item["t"])

        candles[timestamp] = {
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

    print(
        f"Hyperliquid {interval}: {len(candles)} candles",
        flush=True
    )
    return candles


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

    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()

        for row in rows:
            writer.writerow({
                key: row.get(key)
                for key in fields
            })


def write_parquet_from_csv(csv_path, parquet_path):
    connection = duckdb.connect(database=":memory:")
    escaped_csv = str(csv_path.resolve()).replace("'", "''")
    escaped_parquet = str(parquet_path.resolve()).replace("'", "''")

    connection.execute(
        f"""
        COPY (
            SELECT *
            FROM read_csv_auto('{escaped_csv}', header=true)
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
        bucket = (row["timestamp"] // step_ms) * step_ms
        buckets[bucket].append(row)

    output = []

    for bucket, rows in sorted(buckets.items()):
        rows.sort(key=lambda row: row["timestamp"])

        if len(rows) != minutes:
            continue

        expected = [
            bucket + index * 60_000
            for index in range(minutes)
        ]

        actual = [row["timestamp"] for row in rows]

        if actual != expected:
            continue

        output.append({
            "timestamp": bucket,
            "datetime_utc": iso_ms(bucket),
            "open": rows[0]["open"],
            "high": max(row["high"] for row in rows),
            "low": min(row["low"] for row in rows),
            "close": rows[-1]["close"],
            "volume": sum(row["volume"] for row in rows),
            "source": "derived_from_complete_1m"
        })

    return output


def gap_report(rows, start_ms, end_ms):
    """Report absent 1m timestamps without treating them as zero candles."""

    timestamps = sorted(row["timestamp"] for row in rows)
    present = set(timestamps)

    if not timestamps:
        return {
            "rows": 0,
            "first": None,
            "last": None,
            "missing_minutes_inside_active_span": None,
            "gaps": []
        }

    gaps = []
    previous = timestamps[0]

    for current in timestamps[1:]:
        difference = current - previous

        if difference > 60_000:
            gaps.append({
                "after": iso_ms(previous),
                "before": iso_ms(current),
                "missing_minutes": difference // 60_000 - 1
            })

        previous = current

    expected_inside = (
        (timestamps[-1] - timestamps[0]) // 60_000
    ) + 1

    return {
        "rows": len(rows),
        "first": iso_ms(timestamps[0]),
        "last": iso_ms(timestamps[-1]),
        "missing_minutes_inside_active_span": (
            expected_inside - len(present)
        ),
        "gap_count": len(gaps),
        "largest_gap_minutes": max(
            (gap["missing_minutes"] for gap in gaps),
            default=0
        ),
        "gaps": gaps
    }


def main():
    start_ms = int(
        datetime.fromisoformat(
            START_DATE + "T00:00:00+00:00"
        ).timestamp() * 1000
    )

    end_ms = int(
        datetime.fromisoformat(
            END_DATE_EXCLUSIVE + "T00:00:00+00:00"
        ).timestamp() * 1000
    )

    now = utc_now_ms()
    request_start = max(start_ms, now - 90 * 86_400_000)
    request_end = min(end_ms - 1, now)

    report = {
        "market": COIN,
        "venue": DEX,
        "asset_class": ASSET_CLASS,
        "research_window_start_utc": iso_ms(start_ms),
        "research_window_end_exclusive_utc": iso_ms(end_ms),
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
        item["size_bytes"] for item in files.values()
    )

    report["huggingface"] = {
        "dataset": DATASET,
        "license": "CC BY 4.0",
        "daily_files_found": len(files),
        "listed_file_size_bytes": total_size,
        "listed_file_size_gib": round(
            total_size / (1024 ** 3), 3
        )
    }

    if not files:
        raise RuntimeError("No Hugging Face daily candle files found.")

    if total_size > 3 * 1024**3:
        raise RuntimeError(
            "Hugging Face files exceed the 3 GiB safety limit."
        )

    print("2. Reading historical Hugging Face candles...")
    hf_candles = load_hf_candles(files)

    print("3. Fetching recent Hyperliquid candles...")
    hl_1m = load_hyperliquid_candles(
        "1m", request_start, request_end
    )

    hl_15m = load_hyperliquid_candles(
        "15m", request_start, request_end
    )

    # Hyperliquid takes priority for duplicate timestamps.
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
        "3m": build_derived_candles(one_minute_rows, 3),
        "5m": build_derived_candles(one_minute_rows, 5),
        "15m": build_derived_candles(one_minute_rows, 15)
    }

    print("5. Writing CSV and Parquet files...")

    outputs = {
        "candles_1m": one_minute_rows,
        "candles_15m_native_hyperliquid": native_15m_rows,
        "candles_3m_derived": derived["3m"],
        "candles_5m_derived": derived["5m"],
        "candles_15m_derived": derived["15m"]
    }

    for name, rows in outputs.items():
        csv_path = OUTPUT / f"{name}.csv"
        parquet_path = OUTPUT / f"{name}.parquet"

        write_csv(csv_path, rows)
        write_parquet_from_csv(csv_path, parquet_path)

        print(f"{name}: {len(rows)} rows")

    report["hyperliquid"] = {
        "recent_1m_candles": len(hl_1m),
        "native_15m_candles": len(hl_15m),
        "recent_1m_first": (
            iso_ms(min(hl_1m)) if hl_1m else None
        ),
        "recent_1m_last": (
            iso_ms(max(hl_1m)) if hl_1m else None
        ),
        "native_15m_first": (
            iso_ms(min(hl_15m)) if hl_15m else None
        ),
        "native_15m_last": (
            iso_ms(max(hl_15m)) if hl_15m else None
        ),
        "note": (
            "The public candle endpoint has a finite recent-history "
            "limit. Its returned range is reported, not assumed complete."
        )
    }

    report["merged_1m"] = gap_report(
        one_minute_rows, start_ms, end_ms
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
        "Derived 3m, 5m and 15m candles require every constituent 1m candle.",
        "Native Hyperliquid 15m candles are kept in a separate file.",
        "Hugging Face and Hyperliquid sources are identified per row."
    ]

    (OUTPUT / "dataset_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )

    print("\n========== DATASET BUILD COMPLETE ==========")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"\nFiles saved in: {OUTPUT.resolve()}")


if __name__ == "__main__":
    main()

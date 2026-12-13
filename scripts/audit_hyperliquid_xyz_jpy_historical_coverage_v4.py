
#!/usr/bin/env python3
"""
Hyperliquid xyz:JPY Historical Coverage Audit V4.

READ-ONLY:
- Scans the public Hydromancer Hugging Face 1m candle archive.
- Reuses the existing consolidated dataset for recent API observations.
- Does not use AWS, paid services, credentials or private keys.
- Does not send orders.
- Does not fabricate missing candles.

Important:
Reservoir 1m candles are sparse: minutes without recorded trades are
omitted. An absent row is NOT proof that the market was inactive.
"""

from __future__ import annotations

import bisect
import csv
import json
import re
import time
from collections import Counter, defaultdict
from datetime import date, datetime, time as clock_time, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import duckdb
import requests


ROOT = Path(__file__).resolve().parents[1]

DATASET = "Hydromancer/hyperliquid-reservoir"
HF_API = "https://huggingface.co/api/datasets"
HF_FILES = "https://huggingface.co/datasets"

COIN = "xyz:JPY"
DEX = "xyz"
ASSET_CLASS = "perp"

# Reservoir's published one-year snapshot.
ARCHIVE_START = date(2025, 11, 18)
ARCHIVE_END_EXCLUSIVE = date(2026, 11, 18)

CONSOLIDATED_INPUT = (
    ROOT
    / "artifacts"
    / "hyperliquid_xyz_jpy_dataset"
    / "candles_1m.csv"
)

OUTPUT_DIR = (
    ROOT
    / "artifacts"
    / "hyperliquid_xyz_jpy_coverage_v4"
)

MAX_HF_BYTES = 3 * 1024**3
REQUEST_RETRIES = 5
TOKYO = ZoneInfo("Asia/Tokyo")
GOTOBI_DAYS = {5, 10, 15, 20, 25, 30}
DELAY_THRESHOLDS_SECONDS = [60, 300, 900]

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "Carr0ti-USDJPY-Research-Lab/4.0"
})


def iso_utc_ms(value: int | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(
        value / 1000, tz=timezone.utc
    ).isoformat()


def to_epoch_ms(value) -> int:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return int(value.timestamp() * 1000)

    if isinstance(value, (int, float)):
        return int(value * 1000) if value < 10**11 else int(value)

    raise TypeError(f"Unsupported timestamp: {value!r}")


def request_json(url: str, params: dict | None = None):
    last_error = None

    for attempt in range(REQUEST_RETRIES):
        try:
            response = SESSION.get(
                url,
                params=params,
                timeout=90,
            )

            if response.status_code in (429, 500, 502, 503, 504):
                last_error = RuntimeError(
                    f"HTTP {response.status_code}: {response.text[:300]}"
                )
                time.sleep(min(2 ** attempt, 30))
                continue

            response.raise_for_status()
            return response.json()

        except Exception as exc:
            last_error = exc
            if attempt < REQUEST_RETRIES - 1:
                time.sleep(min(2 ** attempt, 30))

    raise RuntimeError(f"Request failed after retries: {last_error}")


def list_archive_files() -> dict[date, dict]:
    """
    List daily candles_1m Parquet files for the archive year.
    The listing is metadata only; Parquet data is read separately.
    """
    url = f"{HF_API}/{DATASET}/tree/main/candles_1m"

    data = request_json(
        url,
        params={
            "recursive": "true",
            "expand": "false",
            "limit": 1000,
        },
    )

    files = {}

    for item in data:
        path = item.get("path", "")
        if not path.endswith(".parquet"):
            continue

        match = re.search(r"(20\d{2}-\d{2}-\d{2})", Path(path).name)
        if not match:
            continue

        day = date.fromisoformat(match.group(1))

        if ARCHIVE_START <= day < ARCHIVE_END_EXCLUSIVE:
            files[day] = {
                "path": path,
                "size_bytes": int(item.get("size", 0)),
            }

    return dict(sorted(files.items()))


def hf_resolve_url(path: str) -> str:
    encoded = "/".join(
        quote(part, safe="")
        for part in path.split("/")
    )
    return f"{HF_FILES}/{DATASET}/resolve/main/{encoded}"


def read_hf_day(connection, day: date, item: dict) -> list[dict]:
    """
    Read only xyz:JPY perp rows from one daily Parquet file.
    DuckDB/httpfs performs remote Parquet range reads.
    """
    url = hf_resolve_url(item["path"])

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
        [url, COIN, DEX, ASSET_CLASS],
    ).fetchall()

    output = []

    for row in rows:
        timestamp = to_epoch_ms(row[0])

        output.append({
            "timestamp": timestamp,
            "datetime_utc": iso_utc_ms(timestamp),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
            "source": "huggingface",
        })

    return output


def read_existing_consolidated() -> dict[int, dict]:
    if not CONSOLIDATED_INPUT.exists():
        raise FileNotFoundError(
            "The existing consolidated dataset is missing: "
            f"{CONSOLIDATED_INPUT}"
        )

    rows = {}

    with CONSOLIDATED_INPUT.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as handle:
        reader = csv.DictReader(handle)

        required = {
            "timestamp", "open", "high", "low", "close", "volume"
        }

        missing = required.difference(reader.fieldnames or [])
        if missing:
            raise ValueError(
                f"Consolidated CSV missing columns: {sorted(missing)}"
            )

        for row in reader:
            timestamp = int(float(row["timestamp"]))

            rows[timestamp] = {
                "timestamp": timestamp,
                "datetime_utc": iso_utc_ms(timestamp),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]),
                "source": row.get("source", "unknown"),
            }

    return rows


def merge_sources(
    hf_rows: dict[int, dict],
    recent_rows: dict[int, dict],
) -> dict[int, dict]:
    """
    Keep all HF historical rows.
    Existing Hyperliquid API rows take priority at duplicate timestamps.
    """
    merged = dict(hf_rows)

    for timestamp, row in recent_rows.items():
        existing = merged.get(timestamp)

        if existing is None:
            merged[timestamp] = row
        elif row.get("source") == "hyperliquid":
            merged[timestamp] = row

    return merged


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    if not rows:
        path.write_text("no_rows\n", encoding="utf-8")
        return

    fields = list(dict.fromkeys(
        key for row in rows for key in row.keys()
    ))

    with path.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_parquet(csv_path: Path, parquet_path: Path) -> None:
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


def classify_day(day: date) -> str:
    if day.day in GOTOBI_DAYS:
        return "gotobi_weekday" if day.weekday() < 5 else "gotobi_weekend"
    return "ordinary_weekday" if day.weekday() < 5 else "weekend_control"


def build_daily_coverage(
    archive_files: dict[date, dict],
    hf_daily_counts: Counter,
    merged_rows: dict[int, dict],
    start_day: date,
    end_day: date,
) -> list[dict]:
    merged_by_day = defaultdict(Counter)

    for row in merged_rows.values():
        day = datetime.fromtimestamp(
            row["timestamp"] / 1000,
            tz=timezone.utc,
        ).date()

        merged_by_day[day][row["source"]] += 1

    output = []
    current = start_day

    while current <= end_day:
        file_item = archive_files.get(current)
        hf_count = hf_daily_counts[current]
        source_counts = merged_by_day[current]

        if file_item is None and source_counts.get("hyperliquid", 0):
            status = "no_hf_file_api_rows_present"
        elif file_item is None:
            status = "no_hf_file_no_consolidated_rows"
        elif hf_count == 0 and source_counts.get("hyperliquid", 0):
            status = "hf_file_present_no_target_rows_api_rows_present"
        elif hf_count == 0:
            status = "hf_file_present_no_target_rows"
        else:
            status = "hf_target_rows_present"

        output.append({
            "date_utc": current.isoformat(),
            "weekday": current.strftime("%A"),
            "day_group_utc_calendar": classify_day(current),
            "hf_daily_file_present": file_item is not None,
            "hf_file_size_bytes": (
                file_item["size_bytes"] if file_item else 0
            ),
            "hf_target_candle_rows": hf_count,
            "merged_candle_rows": sum(source_counts.values()),
            "merged_huggingface_rows": source_counts.get("huggingface", 0),
            "merged_hyperliquid_api_rows": source_counts.get("hyperliquid", 0),
            "coverage_status": status,
            "interpretation": (
                "No target row observed; this does not prove no trading."
            ),
        })

        current += timedelta(days=1)

    return output


def build_observed_gaps(rows: list[dict]) -> list[dict]:
    """
    Report long intervals between observed candle timestamps.
    These are observation gaps, not confirmed no-trade periods.
    """
    ordered = sorted(rows, key=lambda row: row["timestamp"])
    gaps = []

    for previous, current in zip(ordered, ordered[1:]):
        elapsed_ms = current["timestamp"] - previous["timestamp"]

        if elapsed_ms > 60 * 60_000:
            gaps.append({
                "after_observation_utc": iso_utc_ms(previous["timestamp"]),
                "before_observation_utc": iso_utc_ms(current["timestamp"]),
                "elapsed_minutes": round(elapsed_ms / 60_000, 2),
                "unobserved_minute_slots": max(
                    0, int(elapsed_ms // 60_000) - 1
                ),
                "source_before": previous["source"],
                "source_after": current["source"],
                "source_boundary_between": (
                    previous["source"] != current["source"]
                ),
                "warning": (
                    "Observation gap only; do not infer market inactivity."
                ),
            })

    return gaps


def next_observation_delay(
    requested_ms: int,
    timestamps: list[int],
) -> int | None:
    index = bisect.bisect_left(timestamps, requested_ms)

    if index >= len(timestamps):
        return None

    return int((timestamps[index] - requested_ms) / 1000)


def build_gotobi_session_coverage(
    rows: list[dict],
    timestamps: list[int],
) -> list[dict]:
    if not timestamps:
        return []

    first_day = datetime.fromtimestamp(
        timestamps[0] / 1000,
        timezone.utc,
    ).astimezone(TOKYO).date()

    last_day = datetime.fromtimestamp(
        timestamps[-1] / 1000,
        timezone.utc,
    ).astimezone(TOKYO).date()

    sessions = [
        ("pre_fix", clock_time(3, 0), clock_time(9, 55)),
        ("post_fix", clock_time(9, 55), clock_time(10, 20)),
    ]

    output = []
    current = first_day

    while current <= last_day:
        if current.day in GOTOBI_DAYS:
            for session_name, entry_clock, exit_clock in sessions:
                entry_ms = int(
                    datetime.combine(
                        current, entry_clock, tzinfo=TOKYO
                    ).timestamp() * 1000
                )
                exit_ms = int(
                    datetime.combine(
                        current, exit_clock, tzinfo=TOKYO
                    ).timestamp() * 1000
                )

                left = bisect.bisect_left(timestamps, entry_ms)
                right = bisect.bisect_right(timestamps, exit_ms)
                count = max(0, right - left)

                entry_delay = next_observation_delay(
                    entry_ms, timestamps
                )
                exit_delay = next_observation_delay(
                    exit_ms, timestamps
                )

                record = {
                    "date_tokyo": current.isoformat(),
                    "weekday": current.strftime("%A"),
                    "day_group": classify_day(current),
                    "session": session_name,
                    "requested_entry_tokyo": datetime.combine(
                        current, entry_clock, tzinfo=TOKYO
                    ).isoformat(),
                    "requested_exit_tokyo": datetime.combine(
                        current, exit_clock, tzinfo=TOKYO
                    ).isoformat(),
                    "observed_candles_in_session_window": count,
                    "first_observation_after_entry_delay_seconds": entry_delay,
                    "first_observation_after_exit_delay_seconds": exit_delay,
                }

                for threshold in DELAY_THRESHOLDS_SECONDS:
                    suffix = f"{threshold}s"
                    record[f"entry_within_{suffix}"] = (
                        entry_delay is not None
                        and entry_delay <= threshold
                    )
                    record[f"exit_within_{suffix}"] = (
                        exit_delay is not None
                        and exit_delay <= threshold
                    )

                record["warning"] = (
                    "Sparse candle observations; count is not continuous "
                    "market coverage or proof of executable liquidity."
                )

                output.append(record)

        current += timedelta(days=1)

    return output


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("V4: Listing full-year Hugging Face daily files...")
    archive_files = list_archive_files()

    listed_bytes = sum(
        item["size_bytes"] for item in archive_files.values()
    )

    inventory = [
        {
            "date_utc": day.isoformat(),
            "path": item["path"],
            "size_bytes": item["size_bytes"],
        }
        for day, item in archive_files.items()
    ]

    write_csv(OUTPUT_DIR / "huggingface_file_inventory.csv", inventory)

    print(f"Daily files found: {len(archive_files)}")
    print(f"Listed size: {listed_bytes / (1024**3):.3f} GiB")

    if listed_bytes > MAX_HF_BYTES:
        raise RuntimeError(
            f"Safety stop: listed archive size {listed_bytes} bytes "
            f"exceeds the {MAX_HF_BYTES}-byte limit. "
            "No Parquet files were scanned."
        )

    if not archive_files:
        raise RuntimeError("No daily archive files found for the requested year.")

    print("V4: Reading only xyz:JPY rows from each daily file...")

    connection = duckdb.connect(database=":memory:")
    connection.execute("INSTALL httpfs")
    connection.execute("LOAD httpfs")
    connection.execute("SET enable_progress_bar = false")

    hf_rows: dict[int, dict] = {}
    hf_daily_counts = Counter()
    hf_daily_first = {}
    hf_daily_last = {}

    total_files = len(archive_files)

    for index, (day, item) in enumerate(
        archive_files.items(), start=1
    ):
        print(
            f"HF {index}/{total_files}: {day}",
            flush=True,
        )

        day_rows = read_hf_day(connection, day, item)
        hf_daily_counts[day] = len(day_rows)

        if day_rows:
            hf_daily_first[day] = min(
                row["timestamp"] for row in day_rows
            )
            hf_daily_last[day] = max(
                row["timestamp"] for row in day_rows
            )

        for row in day_rows:
            hf_rows[row["timestamp"]] = row

    connection.close()

    print(f"Matching HF candles: {len(hf_rows)}")
    print("V4: Reading the existing recent consolidated dataset...")

    recent_rows = read_existing_consolidated()
    merged = merge_sources(hf_rows, recent_rows)

    if not merged:
        raise RuntimeError("No historical or recent candles were available.")

    merged_rows = [
        merged[timestamp]
        for timestamp in sorted(merged)
    ]
    timestamps = [row["timestamp"] for row in merged_rows]

    first_utc_day = datetime.fromtimestamp(
        timestamps[0] / 1000, timezone.utc
    ).date()
    last_utc_day = datetime.fromtimestamp(
        timestamps[-1] / 1000, timezone.utc
    ).date()

    daily_coverage = build_daily_coverage(
        archive_files,
        hf_daily_counts,
        merged,
        ARCHIVE_START,
        max(last_utc_day, ARCHIVE_END_EXCLUSIVE - timedelta(days=1)),
    )

    gaps = build_observed_gaps(merged_rows)
    gotobi_coverage = build_gotobi_session_coverage(
        merged_rows,
        timestamps,
    )

    source_counts = Counter(
        row["source"] for row in merged_rows
    )

    status_counts = Counter(
        row["coverage_status"] for row in daily_coverage
    )

    hf_days_with_rows = sum(
        1 for count in hf_daily_counts.values() if count > 0
    )
    hf_files_without_target_rows = sum(
        1 for count in hf_daily_counts.values() if count == 0
    )

    print("V4: Writing extended historical dataset and audit reports...")

    candle_csv = OUTPUT_DIR / "candles_1m_extended.csv"
    candle_parquet = OUTPUT_DIR / "candles_1m_extended.parquet"

    write_csv(candle_csv, merged_rows)
    write_parquet(candle_csv, candle_parquet)

    write_csv(
        OUTPUT_DIR / "daily_coverage.csv",
        daily_coverage,
    )
    write_csv(
        OUTPUT_DIR / "observed_gaps_over_60m.csv",
        gaps,
    )
    write_csv(
        OUTPUT_DIR / "gotobi_session_coverage.csv",
        gotobi_coverage,
    )

    report = {
        "project": "USDJPY Gotobi Research Lab",
        "market": COIN,
        "venue": DEX,
        "asset_class": ASSET_CLASS,
        "audit_version": 4,
        "built_at_utc": datetime.now(timezone.utc).isoformat(),
        "read_only": True,
        "paid_services_used": False,
        "aws_used": False,
        "private_keys_used": False,
        "trading_orders_sent": False,
        "archive": {
            "dataset": DATASET,
            "license": "CC BY 4.0",
            "published_snapshot_start": ARCHIVE_START.isoformat(),
            "published_snapshot_end_inclusive": (
                ARCHIVE_END_EXCLUSIVE - timedelta(days=1)
            ).isoformat(),
            "daily_files_found": len(archive_files),
            "listed_file_size_bytes": listed_bytes,
            "listed_file_size_gib": round(
                listed_bytes / (1024**3), 3
            ),
            "daily_files_with_target_rows": hf_days_with_rows,
            "daily_files_with_zero_target_rows": (
                hf_files_without_target_rows
            ),
            "matching_huggingface_candles": len(hf_rows),
        },
        "combined_dataset": {
            "first_observation_utc": iso_utc_ms(timestamps[0]),
            "last_observation_utc": iso_utc_ms(timestamps[-1]),
            "first_utc_date": first_utc_day.isoformat(),
            "last_utc_date": last_utc_day.isoformat(),
            "total_observations": len(merged_rows),
            "source_counts": dict(source_counts),
            "source_priority": (
                "Existing Hyperliquid API observations replace HF rows "
                "only when timestamps are identical."
            ),
        },
        "daily_coverage_status_counts": dict(status_counts),
        "observation_gaps": {
            "threshold_minutes": 60,
            "gap_count_over_threshold": len(gaps),
            "largest_elapsed_gap_minutes": max(
                (row["elapsed_minutes"] for row in gaps),
                default=0,
            ),
            "note": (
                "These are gaps between observed candles. They do not prove "
                "that no trading occurred during the interval."
            ),
        },
        "gotobi_session_coverage": {
            "session_rows": len(gotobi_coverage),
            "sessions": [
                "pre_fix 03:00-09:55 JST",
                "post_fix 09:55-10:20 JST",
            ],
            "delay_thresholds_seconds": DELAY_THRESHOLDS_SECONDS,
            "note": (
                "Counts observed candles only. It does not establish "
                "continuous data coverage or executable liquidity."
            ),
        },
        "outputs": [
            "candles_1m_extended.csv",
            "candles_1m_extended.parquet",
            "daily_coverage.csv",
            "huggingface_file_inventory.csv",
            "observed_gaps_over_60m.csv",
            "gotobi_session_coverage.csv",
            "coverage_audit_v4_report.json",
        ],
        "interpretation_rules": [
            "A missing daily Parquet file is not proof that xyz:JPY did not trade.",
            "A daily file with zero xyz:JPY rows is not proof of no trading.",
            "Reservoir 1m candles omit minutes without recorded trades.",
            "A gap between candle timestamps is an observation gap, not a confirmed no-trade interval.",
            "Historical market listing status is not inferred from current metadata.",
            "No candles are synthesized, interpolated or forward-filled.",
            "Hyperliquid API data is reused from the existing consolidated dataset.",
            "The extended file combines the full available HF snapshot with recent API observations.",
            "The public HF snapshot ends on 2026-11-17; it is not a continuously updated archive.",
        ],
        "limitations": [
            "This audit does not establish historical market listing dates.",
            "This audit cannot distinguish no trades from unavailable or unrecorded data on every empty date.",
            "No 1-second trade reconstruction is performed.",
            "No order book, bid/ask, fee, spread or slippage model is included.",
            "No AWS requester-pays archive is accessed.",
        ],
    }

    (OUTPUT_DIR / "coverage_audit_v4_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print("\n========== V4 COVERAGE AUDIT COMPLETE ==========")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"Output directory: {OUTPUT_DIR.resolve()}")


if __name__ == "__main__":
    main()

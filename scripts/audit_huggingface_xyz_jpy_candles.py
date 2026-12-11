
#!/usr/bin/env python3
"""Audit xyz:JPY 1-minute candles from the public Hugging Face dataset.

Read-only. No AWS, paid services, API keys, private keys, or trading.
Uses DuckDB HTTP range reads to query remote Parquet files.
"""

import json
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote as urlquote

import duckdb
import requests

DATASET = "Hydromancer/hyperliquid-reservoir"
REPO_ID = "Hydromancer/hyperliquid-reservoir"

API_BASE = "https://huggingface.co/api/datasets"
FILE_BASE = "https://huggingface.co/datasets"

COIN = "xyz:JPY"
VENUE = "xyz"
ASSET_CLASS = "perp"

START = date(2026, 9, 12)
END_EXCLUSIVE = date(2026, 11, 18)

# Stop before scanning if selected Parquet files exceed this size.
MAX_TOTAL_FILE_BYTES = 3 * 1024**3

OUTPUT_DIR = Path("artifacts/huggingface_xyz_jpy_candles")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "Carr0ti-USDJPY-Gotobi-Research-Lab/2.0"
})


def get_json(url, params=None):
    last_error = None

    for attempt in range(4):
        try:
            response = SESSION.get(
                url,
                params=params,
                timeout=90,
            )

            if response.status_code in (
                429, 500, 502, 503, 504
            ):
                last_error = RuntimeError(
                    f"HTTP {response.status_code}: "
                    f"{response.text[:500]}"
                )
                time.sleep(2 * (attempt + 1))
                continue

            response.raise_for_status()
            return response.json()

        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            time.sleep(2 * (attempt + 1))

    raise RuntimeError(f"Request failed: {last_error}")


def list_candle_files():
    """Find daily candles_1m Parquet files through the HF Hub API."""

    paths_to_try = [
        "candles_1m",
        "",
    ]

    payload = None
    last_error = None

    for folder in paths_to_try:
        tree_url = f"{API_BASE}/{REPO_ID}/tree/main"

        if folder:
            tree_url += "/" + urlquote(folder, safe="/")

        try:
            payload = get_json(
                tree_url,
                {
                    "recursive": "true",
                    "expand": "false",
                    "limit": 1000,
                },
            )

            if isinstance(payload, list):
                break

            raise RuntimeError(
                "Unexpected Hugging Face tree response."
            )

        except Exception as exc:
            last_error = exc
            payload = None

    if payload is None:
        raise RuntimeError(
            f"Could not list candle files: {last_error}"
        )

    date_pattern = re.compile(r"(20\d{2}-\d{2}-\d{2})")
    files = {}

    for item in payload:
        path = item.get("path", "")

        if not path.endswith(".parquet"):
            continue

        if "candles_1m" not in path:
            continue

        match = date_pattern.search(path)

        if not match:
            continue

        day = match.group(1)

        try:
            parsed_day = date.fromisoformat(day)
        except ValueError:
            continue

        if not (START <= parsed_day < END_EXCLUSIVE):
            continue

        files[day] = {
            "path": path,
            "size_bytes": int(item.get("size", 0)),
            "exists": True,
        }

    return dict(sorted(files.items()))


def resolve_url(path):
    encoded = "/".join(
        urlquote(part, safe="")
        for part in path.split("/")
    )

    return (
        f"{FILE_BASE}/{REPO_ID}/resolve/main/"
        f"{encoded}"
    )


def inspect_schema(connection, url):
    rows = connection.execute(
        "DESCRIBE SELECT * FROM read_parquet(?)",
        [url],
    ).fetchall()

    return {row[0] for row in rows}


def scan_file(connection, path):
    """Query one daily Parquet file without saving a local copy."""

    url = resolve_url(path)
    columns = inspect_schema(connection, url)

    required = {
        "coin",
        "dex",
        "asset_class",
        "open",
        "high",
        "low",
        "close",
        "volume",
    }

    missing = sorted(required - columns)

    if missing:
        raise RuntimeError(
            f"Missing required columns: {missing}. "
            f"Available columns: {sorted(columns)}"
        )

    time_column = (
        "minute" if "minute" in columns
        else "timestamp" if "timestamp" in columns
        else None
    )

    if time_column is None:
        raise RuntimeError(
            "Neither minute nor timestamp column exists."
        )

    optional_trade_count = (
        ", SUM(trade_count)"
        if "trade_count" in columns
        else ""
    )

    aggregate_sql = f"""
        SELECT
            COUNT(*) AS candle_rows,
            COUNT(DISTINCT "{time_column}") AS unique_minutes,
            MIN("{time_column}") AS first_minute,
            MAX("{time_column}") AS last_minute,
            SUM(volume) AS total_volume
            {optional_trade_count}
        FROM read_parquet(?)
        WHERE coin = ?
          AND dex = ?
          AND asset_class = ?
    """

    result = connection.execute(
        aggregate_sql,
        [url, COIN, VENUE, ASSET_CLASS],
    ).fetchone()

    candle_rows = int(result[0] or 0)
    unique_minutes = int(result[1] or 0)
    first_minute = result[2]
    last_minute = result[3]
    total_volume = result[4]

    trade_count_total = (
        int(result[5] or 0)
        if "trade_count" in columns and result[5] is not None
        else None
    )

    samples = connection.execute(
        f"""
        SELECT
            "{time_column}",
            open,
            high,
            low,
            close,
            volume
        FROM read_parquet(?)
        WHERE coin = ?
          AND dex = ?
          AND asset_class = ?
        ORDER BY "{time_column}"
        LIMIT 5
        """,
        [url, COIN, VENUE, ASSET_CLASS],
    ).fetchall()

    missing_minutes = None

    if first_minute is not None and last_minute is not None:
        span_seconds = (
            last_minute - first_minute
        ).total_seconds()

        expected_minutes = int(span_seconds // 60) + 1

        missing_minutes = max(
            0,
            expected_minutes - unique_minutes,
        )

    return {
        "candle_rows": candle_rows,
        "unique_minutes": unique_minutes,
        "first_minute_utc": (
            str(first_minute) if first_minute is not None else None
        ),
        "last_minute_utc": (
            str(last_minute) if last_minute is not None else None
        ),
        "missing_minutes_inside_active_span": missing_minutes,
        "total_volume": (
            str(total_volume) if total_volume is not None else None
        ),
        "trade_count_total": trade_count_total,
        "sample_candles": [
            {
                "minute": str(row[0]),
                "open": str(row[1]),
                "high": str(row[2]),
                "low": str(row[3]),
                "close": str(row[4]),
                "volume": str(row[5]),
            }
            for row in samples
        ],
    }


def main():
    report = {
        "dataset": DATASET,
        "dataset_license": "CC BY 4.0",
        "market": COIN,
        "venue": VENUE,
        "asset_class": ASSET_CLASS,
        "timeframe": "1m",
        "requested_start_utc": (
            START.isoformat() + "T00:00:00Z"
        ),
        "requested_end_utc_exclusive": (
            END_EXCLUSIVE.isoformat() + "T00:00:00Z"
        ),
        "checked_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),
        "aws_used": False,
        "paid_services_used": False,
        "credentials_used": False,
        "local_parquet_downloads_saved": False,
        "status": "not_checked",
    }

    try:
        print("Listing daily 1-minute candle files...")

        daily_files = list_candle_files()
        report["daily_files"] = daily_files

        requested_days = (
            END_EXCLUSIVE - START
        ).days

        found_days = set(daily_files)

        expected_days = {
            (START + timedelta(days=i)).isoformat()
            for i in range(requested_days)
        }

        missing_days = sorted(expected_days - found_days)

        total_bytes = sum(
            item["size_bytes"]
            for item in daily_files.values()
        )

        report["days_requested"] = requested_days
        report["daily_files_found"] = len(daily_files)
        report["daily_files_missing"] = missing_days
        report["listed_file_bytes_total"] = total_bytes
        report["listed_file_gib_total"] = round(
            total_bytes / (1024**3),
            3,
        )
        report["max_scan_file_bytes"] = MAX_TOTAL_FILE_BYTES

        print(
            f"Found {len(daily_files)} of "
            f"{requested_days} daily files."
        )

        print(
            "Combined listed size: "
            f"{report['listed_file_gib_total']} GiB"
        )

        if total_bytes > MAX_TOTAL_FILE_BYTES:
            report["status"] = "preflight_size_limit_exceeded"
            report["message"] = (
                "Stopped before scanning because the selected "
                "daily candle files exceed the safety limit. "
                "No Parquet files were queried."
            )

        elif not daily_files:
            report["status"] = "no_daily_files_found"
            report["message"] = (
                "No daily candles_1m Parquet files were found "
                "in the requested date range."
            )

        else:
            print("Loading DuckDB HTTPFS...")

            connection = duckdb.connect(database=":memory:")
            connection.execute("INSTALL httpfs")
            connection.execute("LOAD httpfs")
            connection.execute(
                "SET enable_progress_bar = false"
            )

            daily_results = []
            errors = []

            existing_items = list(daily_files.items())

            for index, (day, item) in enumerate(
                existing_items,
                start=1,
            ):
                print(
                    f"[{index}/{len(existing_items)}] "
                    f"Checking {day}...",
                    flush=True,
                )

                try:
                    result = scan_file(
                        connection,
                        item["path"],
                    )

                    result["date"] = day
                    result["file_size_bytes"] = (
                        item["size_bytes"]
                    )

                    daily_results.append(result)

                    print(
                        f"  Candles: {result['candle_rows']}; "
                        f"unique minutes: {result['unique_minutes']}",
                        flush=True,
                    )

                except Exception as exc:
                    errors.append({
                        "date": day,
                        "error": str(exc),
                    })

                    print(
                        f"  ERROR: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )

            connection.close()

            report["daily_results"] = daily_results
            report["daily_scan_errors"] = errors

            report["days_successfully_scanned"] = (
                len(daily_results)
            )

            report["days_with_candles"] = sum(
                1 for row in daily_results
                if row["candle_rows"] > 0
            )

            report["days_with_zero_candles"] = sum(
                1 for row in daily_results
                if row["candle_rows"] == 0
            )

            report["candle_rows_total"] = sum(
                row["candle_rows"]
                for row in daily_results
            )

            report["unique_minutes_total"] = sum(
                row["unique_minutes"]
                for row in daily_results
            )

            report["missing_minutes_inside_active_spans_total"] = sum(
                row["missing_minutes_inside_active_span"] or 0
                for row in daily_results
            )

            if errors or len(daily_results) != len(existing_items):
                report["status"] = "partial_scan"

            elif report["candle_rows_total"] > 0:
                report["status"] = "candles_found"

            else:
                report["status"] = "no_candles_found"

            report["message"] = (
                "Queried actual daily candles_1m Parquet files. "
                "Missing dates and scan errors are reported "
                "separately. Minutes without trades may be absent "
                "from the source dataset."
            )

    except Exception as exc:
        report["status"] = "audit_failed"
        report["error"] = str(exc)

        print(
            f"AUDIT FAILED: {exc}",
            file=sys.stderr,
        )

    report_path = OUTPUT_DIR / "report.json"

    report_path.write_text(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print("\n========== CANDLE AUDIT RESULT ==========")
    print(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False,
        )
    )

    print(f"\nReport saved to: {report_path}")

    return (
        1 if report["status"] == "audit_failed"
        else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())

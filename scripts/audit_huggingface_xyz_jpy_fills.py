
#!/usr/bin/env python3
"""Audit xyz:JPY fills using actual daily Hugging Face Parquet files.

Read-only. No AWS, paid services, API keys, private keys, or trading.
Uses DuckDB HTTP range reads to query remote Parquet files.
"""

import json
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

VENUE = "xyz"
COIN = "xyz:JPY"

START = date(2026, 9, 12)
END_EXCLUSIVE = date(2026, 11, 18)

# Safety limit for the combined sizes of the selected daily files.
MAX_TOTAL_FILE_BYTES = 15 * 1024**3

OUTPUT_DIR = Path("artifacts/huggingface_xyz_jpy_fills")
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

            if response.status_code in (429, 500, 502, 503, 504):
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


def list_daily_files():
    """Find actual daily files using the Hugging Face Hub API."""

    tree_url = (
        f"{API_BASE}/{REPO_ID}/tree/main/"
        f"fills_perp/{VENUE}"
    )

    payload = get_json(
        tree_url,
        {
            "recursive": "false",
            "expand": "false",
            "limit": 1000,
        },
    )

    files = {}
    day = START

    while day < END_EXCLUSIVE:
        filename = (
            f"fills_perp_{VENUE}_{day.isoformat()}.parquet"
        )

        expected_path = (
            f"fills_perp/{VENUE}/{filename}"
        )

        entry = next(
            (
                item for item in payload
                if item.get("path") == expected_path
                or item.get("path") == filename
            ),
            None,
        )

        files[day.isoformat()] = {
            "path": expected_path if entry else None,
            "size_bytes": (
                int(entry.get("size", 0))
                if entry else 0
            ),
            "exists": entry is not None,
        }

        day += timedelta(days=1)

    return files


def resolve_url(path):
    encoded = "/".join(
        urlquote(part, safe="")
        for part in path.split("/")
    )

    return (
        f"{FILE_BASE}/{REPO_ID}/resolve/main/"
        f"{encoded}"
    )


def scan_file(connection, path):
    """Query one remote Parquet file without saving a local copy."""

    url = resolve_url(path)

    count_sql = """
        SELECT
            COUNT(*) AS crossed_rows,
            COUNT(DISTINCT trade_id) AS distinct_trade_ids,
            MIN(timestamp) AS first_trade_utc,
            MAX(timestamp) AS last_trade_utc
        FROM read_parquet(?)
        WHERE coin = ?
          AND dex = ?
          AND asset_class = 'perp'
          AND crossed = TRUE
    """

    result = connection.execute(
        count_sql,
        [url, COIN, VENUE],
    ).fetchone()

    samples = connection.execute(
        """
        SELECT
            timestamp,
            coin,
            dex,
            side,
            price,
            size,
            trade_id,
            crossed
        FROM read_parquet(?)
        WHERE coin = ?
          AND dex = ?
          AND asset_class = 'perp'
          AND crossed = TRUE
        ORDER BY timestamp
        LIMIT 3
        """,
        [url, COIN, VENUE],
    ).fetchall()

    return {
        "crossed_rows": int(result[0] or 0),
        "distinct_trade_ids": int(result[1] or 0),
        "first_trade_utc": (
            str(result[2]) if result[2] is not None else None
        ),
        "last_trade_utc": (
            str(result[3]) if result[3] is not None else None
        ),
        "sample_rows": [
            {
                "timestamp": str(row[0]),
                "coin": row[1],
                "dex": row[2],
                "side": row[3],
                "price": str(row[4]),
                "size": str(row[5]),
                "trade_id": str(row[6]),
                "crossed": bool(row[7]),
            }
            for row in samples
        ],
    }


def main():
    report = {
        "dataset": DATASET,
        "source": (
            "Daily fills_perp/xyz Parquet files "
            "via public Hugging Face HTTPS"
        ),
        "market": COIN,
        "venue": VENUE,
        "asset_class": "perp",
        "deduplication": (
            "crossed=true; distinct trade_id also reported"
        ),
        "requested_start_utc": (
            START.isoformat() + "T00:00:00Z"
        ),
        "requested_end_utc_exclusive": (
            END_EXCLUSIVE.isoformat() + "T00:00:00Z"
        ),
        "checked_at_utc": (
            datetime.now(timezone.utc).isoformat()
        ),
        "aws_used": False,
        "paid_services_used": False,
        "credentials_used": False,
        "status": "not_checked",
    }

    try:
        print(
            "Listing actual daily Parquet files "
            "from Hugging Face..."
        )

        daily_files = list_daily_files()
        report["daily_files"] = daily_files

        existing = [
            (day, item)
            for day, item in daily_files.items()
            if item["exists"]
        ]

        missing = [
            day
            for day, item in daily_files.items()
            if not item["exists"]
        ]

        total_bytes = sum(
            item["size_bytes"]
            for _, item in existing
        )

        report["days_requested"] = (
            END_EXCLUSIVE - START
        ).days

        report["daily_files_found"] = len(existing)
        report["daily_files_missing"] = missing
        report["listed_file_bytes_total"] = total_bytes

        report["listed_file_gib_total"] = round(
            total_bytes / (1024**3),
            3,
        )

        report["max_scan_file_bytes"] = (
            MAX_TOTAL_FILE_BYTES
        )

        print(
            f"Found {len(existing)} of "
            f"{report['days_requested']} daily files."
        )

        print(
            "Combined listed size: "
            f"{report['listed_file_gib_total']} GiB"
        )

        if total_bytes > MAX_TOTAL_FILE_BYTES:
            report["status"] = (
                "preflight_size_limit_exceeded"
            )

            report["message"] = (
                "Stopped before scanning because the selected "
                "daily files exceed the configured safety limit. "
                "No Parquet files were scanned."
            )

        elif not existing:
            report["status"] = "no_daily_files_found"

            report["message"] = (
                "No daily xyz venue files were found "
                "in the requested date range."
            )

        else:
            print(
                "Loading DuckDB HTTPFS for remote "
                "Parquet range reads..."
            )

            connection = duckdb.connect(
                database=":memory:"
            )

            connection.execute("INSTALL httpfs")
            connection.execute("LOAD httpfs")
            connection.execute(
                "SET enable_progress_bar = false"
            )

            daily_results = []
            errors = []

            for index, (day, item) in enumerate(
                existing,
                start=1,
            ):
                try:
                    print(
                        f"[{index}/{len(existing)}] "
                        f"Scanning {day} "
                        f"({item['size_bytes']:,} bytes)...",
                        flush=True,
                    )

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
                        f"  {result['crossed_rows']} "
                        "crossed fills; "
                        f"{result['distinct_trade_ids']} "
                        "distinct trade IDs",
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

            report["days_with_trades"] = sum(
                1 for row in daily_results
                if row["crossed_rows"] > 0
            )

            report["days_with_zero_trades"] = sum(
                1 for row in daily_results
                if row["crossed_rows"] == 0
            )

            report["crossed_fill_rows_total"] = sum(
                row["crossed_rows"]
                for row in daily_results
            )

            report["distinct_trade_ids_total"] = sum(
                row["distinct_trade_ids"]
                for row in daily_results
            )

            if errors or len(daily_results) != len(existing):
                report["status"] = "partial_scan"

            elif report["crossed_fill_rows_total"] > 0:
                report["status"] = "trades_found"

            else:
                report["status"] = (
                    "no_trades_in_available_daily_files"
                )

            report["message"] = (
                "This audit queried actual daily Parquet files, "
                "not the Dataset Viewer filter endpoint. "
                "Missing files and scan errors are reported "
                "separately. No local Parquet copies were saved."
            )

    except Exception as exc:
        report["status"] = "audit_failed"
        report["error"] = str(exc)

        print(
            f"AUDIT FAILED: {exc}",
            file=sys.stderr,
        )

    report_path = (
        OUTPUT_DIR / "report.json"
    )

    report_path.write_text(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print("\n========== AUDIT RESULT ==========")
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

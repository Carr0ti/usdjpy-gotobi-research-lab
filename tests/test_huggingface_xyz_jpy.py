#!/usr/bin/env python3
"""Read-only check for xyz:JPY in Hydromancer's free Hugging Face dataset."""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

DATASET = "Hydromancer/hyperliquid-reservoir"
CONFIG = "candles_1m"
SPLIT = "train"
COIN = "xyz:JPY"
DEX = "xyz"
BASE_URL = "https://datasets-server.huggingface.co"

OUTPUT_DIR = Path("artifacts/huggingface_xyz_jpy")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def query_filter(where, offset=0, length=5):
    url = f"{BASE_URL}/filter"
    params = {
        "dataset": DATASET,
        "config": CONFIG,
        "split": SPLIT,
        "where": where,
        "offset": offset,
        "length": length,
    }

    response = requests.get(url, params=params, timeout=90)
    if not response.ok:
        raise RuntimeError(
            f"Hugging Face filter API returned HTTP "
            f"{response.status_code}: {response.text[:1500]}"
        )

    return response.json()


def extract_rows(payload):
    result = []
    for item in payload.get("rows", []):
        row = item.get("row", item)
        if isinstance(row, dict):
            result.append(row)
    return result


def main():
    now = datetime.now(timezone.utc).isoformat()

    base_filter = (
        f'"coin"=\'{COIN}\' AND '
        f'"dex"=\'{DEX}\' AND '
        f'"asset_class"=\'perp\''
    )

    report = {
        "dataset": DATASET,
        "config": CONFIG,
        "split": SPLIT,
        "market": COIN,
        "venue": DEX,
        "asset_class": "perp",
        "checked_at_utc": now,
        "source": "Hugging Face Dataset Viewer Filter API",
        "paid_services_used": False,
        "aws_used": False,
        "status": "not_checked",
    }

    try:
        print(f"Checking {DATASET}")
        print(f"Market filter: {base_filter}")

        first_payload = query_filter(base_filter, offset=0, length=5)
        total = first_payload.get("num_rows_total")

        if total is None:
            raise RuntimeError(
                "The dataset response did not include num_rows_total. "
                "Cannot verify the total row count."
            )

        total = int(total)
        first_rows = extract_rows(first_payload)

        report["total_rows"] = total
        report["first_rows"] = first_rows
        report["market_found"] = total > 0

        if total == 0:
            report["status"] = "market_not_found"
            report["message"] = (
                "No matching xyz:JPY perpetual candles were returned "
                "by the Hugging Face dataset filter."
            )
        else:
            last_offset = max(total - 5, 0)
            last_payload = query_filter(
                base_filter,
                offset=last_offset,
                length=5,
            )
            last_rows = extract_rows(last_payload)

            report["last_rows"] = last_rows

            timestamps = []
            for row in first_rows + last_rows:
                value = row.get("minute")
                if value is not None:
                    timestamps.append(str(value))

            report["sample_timestamps"] = timestamps
            report["status"] = "market_found"
            report["message"] = (
                "The exact market was found. First and last sample rows "
                "were retrieved. Full date coverage still needs auditing."
            )

        # Check the project's requested historical window.
        window_filter = (
            f'{base_filter} AND '
            '"minute">=\'2026-09-12\' AND '
            '"minute"<\'2026-11-18\''
        )

        try:
            window_payload = query_filter(
                window_filter,
                offset=0,
                length=5,
            )
            report["requested_window"] = {
                "start_utc": "2026-09-12T00:00:00Z",
                "end_utc_exclusive": "2026-11-18T00:00:00Z",
                "matching_rows": window_payload.get("num_rows_total"),
                "sample_rows": extract_rows(window_payload),
            }
        except Exception as exc:
            report["requested_window"] = {
                "status": "window_filter_failed",
                "error": str(exc),
            }

    except Exception as exc:
        report["status"] = "check_failed"
        report["error"] = str(exc)
        print(f"CHECK FAILED: {exc}", file=sys.stderr)

    report_path = OUTPUT_DIR / "report.json"
    report_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print("\n========== RESULT ==========")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"\nReport saved to: {report_path}")

    if report["status"] == "check_failed":
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

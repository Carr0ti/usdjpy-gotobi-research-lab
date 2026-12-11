
#!/usr/bin/env python3
"""Read-only audit of xyz:JPY fills in Hydromancer's free HF snapshot."""

import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

DATASET = "Hydromancer/hyperliquid-reservoir"
BASE_URL = "https://datasets-server.huggingface.co"
CONFIG = "fills_perp"
SPLIT = "train"
COIN = "xyz:JPY"
DEX = "xyz"
START = date(2026, 9, 12)
END_EXCLUSIVE = date(2026, 11, 18)

OUTPUT_DIR = Path("artifacts/huggingface_xyz_jpy_fills")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "Carr0ti-USDJPY-Gotobi-Research-Lab/1.0"
})


def get_json(endpoint, params):
    url = f"{BASE_URL}/{endpoint}"
    last_error = None

    for attempt in range(3):
        try:
            response = SESSION.get(url, params=params, timeout=60)

            if response.status_code in (429, 500, 502, 503, 504):
                last_error = RuntimeError(
                    f"HTTP {response.status_code}: {response.text[:800]}"
                )
                time.sleep(2 * (attempt + 1))
                continue

            if not response.ok:
                raise RuntimeError(
                    f"HTTP {response.status_code}: {response.text[:1200]}"
                )

            return response.json()

        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            time.sleep(2 * (attempt + 1))

    raise RuntimeError(str(last_error))


def quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def base_where():
    return (
        f'"coin"={quote(COIN)} AND '
        f'"dex"={quote(DEX)} AND '
        f'"asset_class"={quote("perp")} AND '
        '"crossed"=true'
    )


def count_for_day(day):
    next_day = day + timedelta(days=1)

    where = (
        base_where()
        + f' AND "timestamp">={quote(day.isoformat())}'
        + f' AND "timestamp"<{quote(next_day.isoformat())}'
    )

    payload = get_json("filter", {
        "dataset": DATASET,
        "config": CONFIG,
        "split": SPLIT,
        "where": where,
        "offset": 0,
        "length": 1,
    })

    total = payload.get("num_rows_total")

    if total is None:
        raise RuntimeError("Filter response omitted num_rows_total")

    rows = payload.get("rows", [])
    sample = rows[0].get("row", rows[0]) if rows else None

    return {
        "date": day.isoformat(),
        "unique_trade_rows": int(total),
        "sample": sample,
    }


def main():
    report = {
        "dataset": DATASET,
        "config": CONFIG,
        "split": SPLIT,
        "market": COIN,
        "venue": DEX,
        "asset_class": "perp",
        "deduplication": (
            "crossed=true (one record per trade, "
            "according to dataset documentation)"
        ),
        "requested_start_utc": START.isoformat() + "T00:00:00Z",
        "requested_end_utc_exclusive": (
            END_EXCLUSIVE.isoformat() + "T00:00:00Z"
        ),
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "aws_used": False,
        "paid_services_used": False,
        "parquet_files_downloaded": 0,
        "status": "not_checked",
    }

    try:
        print(f"Checking Hugging Face dataset: {DATASET}")

        splits = get_json("splits", {"dataset": DATASET})

        available = [
            {
                "config": item.get("config"),
                "split": item.get("split"),
            }
            for item in splits.get("splits", [])
        ]

        report["available_configs_and_splits"] = available

        matches = [
            item for item in available
            if item["config"] == CONFIG
            and item["split"] == SPLIT
        ]

        if not matches:
            report["status"] = "fills_perp_config_unavailable"
            report["message"] = (
                "The public Dataset Viewer does not expose "
                "fills_perp/train. No large files were downloaded. "
                "Check available_configs_and_splits."
            )

        else:
            window_where = (
                base_where()
                + f' AND "timestamp">={quote(START.isoformat())}'
                + f' AND "timestamp"<{quote(END_EXCLUSIVE.isoformat())}'
            )

            window = get_json("filter", {
                "dataset": DATASET,
                "config": CONFIG,
                "split": SPLIT,
                "where": window_where,
                "offset": 0,
                "length": 5,
            })

            total = window.get("num_rows_total")

            if total is None:
                raise RuntimeError(
                    "Window filter omitted num_rows_total"
                )

            window_rows = [
                item.get("row", item)
                for item in window.get("rows", [])
            ]

            report["window_unique_trade_rows"] = int(total)
            report["window_sample_rows"] = window_rows

            daily = []
            errors = []
            day = START

            while day < END_EXCLUSIVE:
                try:
                    result = count_for_day(day)
                    daily.append(result)
                    print(
                        f"{day.isoformat()}: "
                        f"{result['unique_trade_rows']} fills"
                    )
                except Exception as exc:
                    errors.append({
                        "date": day.isoformat(),
                        "error": str(exc),
                    })
                    print(
                        f"WARNING {day.isoformat()}: {exc}",
                        file=sys.stderr,
                    )

                day += timedelta(days=1)

            report["daily_counts"] = daily
            report["daily_query_errors"] = errors
            report["days_requested"] = (
                END_EXCLUSIVE - START
            ).days
            report["days_successfully_checked"] = len(daily)
            report["days_with_trades"] = sum(
                1 for item in daily
                if item["unique_trade_rows"] > 0
            )
            report["days_with_zero_trades"] = sum(
                1 for item in daily
                if item["unique_trade_rows"] == 0
            )
            report["daily_count_sum"] = sum(
                item["unique_trade_rows"] for item in daily
            )

            if errors:
                report["status"] = "partial_audit"
            elif int(total) == 0:
                report["status"] = "no_trades_in_requested_window"
            else:
                report["status"] = "trades_found"

            report["message"] = (
                "Coverage audit only. No raw files were downloaded "
                "and no candles were reconstructed. If trades are "
                "found, the next step is a bounded data retrieval "
                "and candle reconstruction."
            )

    except Exception as exc:
        report["status"] = "audit_failed"
        report["error"] = str(exc)
        print(f"AUDIT FAILED: {exc}", file=sys.stderr)

    report_path = OUTPUT_DIR / "report.json"

    report_path.write_text(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False,
            default=str,
        ),
        encoding="utf-8",
    )

    print("\n========== AUDIT RESULT ==========")
    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    print(f"\nReport saved to: {report_path}")

    return 1 if report["status"] == "audit_failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())

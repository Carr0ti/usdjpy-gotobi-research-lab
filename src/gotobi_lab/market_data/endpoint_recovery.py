
"""Bounded, read-only recovery checks for selected Dukascopy BI5 endpoints.

Retries only previously inconclusive daily endpoints. Hourly checks are
attempted only when that date's daily file is successfully retrieved and
validated, allowing exact overlap comparisons without broad re-probing.
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

from gotobi_lab.market_data.format_probe import (
    Fetch,
    TRANSIENT_HTTP_STATUSES,
    _decode_raw,
    _daily_url,
    _hourly_url,
    _utc_hour_rows,
)

DEFAULT_TARGETS = {
    "2003-06-02": (0, 6, 12, 18, 21),
    "2026-11-27": (12,),
    "2026-11-30": (6, 12),
}
DEFAULT_DATES = tuple(DEFAULT_TARGETS)
MAX_DAILY_ATTEMPTS = 3
MAX_HOURLY_ATTEMPTS = 2


def _attempt_endpoint(
    url: str,
    layout: str,
    fetch: Fetch,
    max_attempts: int,
    backoff_seconds: float,
    sleep: Callable[[float], None],
) -> dict[str, Any]:
    attempts: list[dict[str, Any]] = []
    valid_rows = None

    for number in range(1, max_attempts + 1):
        payload, status, error = fetch(url)

        outcome = {
            "attempt": number,
            "http_status": status,
            "error": error,
            "status": (
                "success" if payload is not None else
                "not_found" if status == 404 else
                "empty" if status == 200 else
                "transient_failure"
                if status in TRANSIENT_HTTP_STATUSES or status is None
                else "failed"
            ),
        }

        if payload is not None:
            try:
                rows = _decode_raw(payload, layout)
                if not rows:
                    outcome["status"] = "empty"
                    outcome["error"] = (
                        "Valid BI5 payload contains zero records"
                    )
                else:
                    valid_rows = rows
                    outcome["sha256"] = hashlib.sha256(
                        payload
                    ).hexdigest()
                    outcome["compressed_bytes"] = len(payload)
                    outcome["record_count"] = len(rows)
            except Exception as exc:
                outcome["status"] = "invalid"
                outcome["error"] = (
                    f"{type(exc).__name__}: {exc}"
                )

        attempts.append(outcome)

        # Only retry transient outcomes. A 404 is terminal for this URL.
        if outcome["status"] != "transient_failure":
            break

        if number < max_attempts and backoff_seconds:
            sleep(backoff_seconds * (2 ** (number - 1)))

    final = attempts[-1]

    return {
        "status": final["status"],
        "http_status": final["http_status"],
        "error": final["error"],
        "attempt_count": len(attempts),
        "attempts": attempts,
        "sha256": final.get("sha256"),
        "compressed_bytes": final.get("compressed_bytes", 0),
        "record_count": final.get("record_count", 0),
        "_rows": valid_rows,
    }


def run_endpoint_recovery(
    output: Path,
    fetch: Fetch,
    dates: list[date] | None = None,
    delay_seconds: float = 1.0,
    backoff_seconds: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Retry targeted daily endpoints; sample hourly only after daily success."""

    selected = (
        dates
        if dates is not None
        else [date.fromisoformat(value) for value in DEFAULT_DATES]
    )

    if not selected:
        raise ValueError("At least one recovery date is required")

    if len(set(selected)) != len(selected):
        raise ValueError("Recovery dates must be unique")

    if delay_seconds < 0 or backoff_seconds < 0:
        raise ValueError("Delays cannot be negative")

    results = []

    for day in selected:
        daily = _attempt_endpoint(
            _daily_url(day),
            "daily",
            fetch,
            MAX_DAILY_ATTEMPTS,
            backoff_seconds,
            sleep,
        )

        daily_rows = daily.pop("_rows")
        hourly_results = []
        comparisons = []

        hours = DEFAULT_TARGETS.get(day.isoformat(), ())

        # Never probe hourly endpoints unless daily data is valid.
        if daily_rows is not None:
            for hour in hours:
                if delay_seconds:
                    sleep(delay_seconds)

                hourly = _attempt_endpoint(
                    _hourly_url(day, hour),
                    "hourly",
                    fetch,
                    MAX_HOURLY_ATTEMPTS,
                    backoff_seconds,
                    sleep,
                )

                hourly_rows = hourly.pop("_rows")
                comparison = None

                if hourly_rows is not None:
                    daily_rows_for_hour = _utc_hour_rows(
                        daily_rows, hour
                    )

                    comparison = {
                        "hour_utc": hour,
                        "daily_record_count": len(
                            daily_rows_for_hour
                        ),
                        "hourly_record_count": len(hourly_rows),
                        "exact_match": (
                            hourly_rows == daily_rows_for_hour
                        ),
                    }

                    comparisons.append(comparison)

                hourly_results.append({
                    "hour_utc": hour,
                    **hourly,
                    "comparison": comparison,
                })

        results.append({
            "date_utc": day.isoformat(),
            "daily": daily,
            "hourly_checks": hourly_results,
            "overlap_comparisons": comparisons,
            "daily_hourly_mismatch_count": sum(
                not item["exact_match"]
                for item in comparisons
            ),
            "backtest_eligible": False,
        })

        if delay_seconds:
            sleep(delay_seconds)

    summary = {
        "date_count": len(results),
        "daily_status_counts": {},
        "daily_success_count": sum(
            row["daily"]["status"] == "success"
            for row in results
        ),
        "daily_attempt_count": sum(
            row["daily"]["attempt_count"]
            for row in results
        ),
        "hourly_endpoint_count": sum(
            len(row["hourly_checks"])
            for row in results
        ),
        "hourly_success_count": sum(
            item["status"] == "success"
            for row in results
            for item in row["hourly_checks"]
        ),
        "overlap_comparison_count": sum(
            len(row["overlap_comparisons"])
            for row in results
        ),
        "overlap_match_count": sum(
            item["exact_match"]
            for row in results
            for item in row["overlap_comparisons"]
        ),
        "overlap_mismatch_count": sum(
            not item["exact_match"]
            for row in results
            for item in row["overlap_comparisons"]
        ),
        "backtest_eligible": False,
    }

    for row in results:
        status = row["daily"]["status"]
        summary["daily_status_counts"][status] = (
            summary["daily_status_counts"].get(status, 0) + 1
        )

    report = {
        "generated_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),
        "recovery_version": "1.3.3",
        "provider": "Dukascopy USDJPY",
        "policy": {
            "daily_attempts_max": MAX_DAILY_ATTEMPTS,
            "hourly_attempts_max": MAX_HOURLY_ATTEMPTS,
            "hourly_checks_only_after_valid_daily": True,
            "daily_retry_backoff_seconds": backoff_seconds,
            "between_endpoint_delay_seconds": delay_seconds,
            "production_database_modified": False,
            "backtest_eligible": False,
        },
        "dates": results,
        "summary": summary,
        "limitations": [
            "This is a targeted endpoint recovery check, not a complete historical download.",
            "Only listed hourly buckets are checked, and only after a valid daily payload is obtained.",
            "HTTP 404 applies only to the exact endpoint; transient errors do not prove data absence.",
            "Exact equality is checked only for hourly endpoints that succeed alongside the daily endpoint.",
            "No production database is read or modified; recovered payloads are not persisted.",
            "All results remain ineligible for backtesting.",
        ],
    }

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    return report

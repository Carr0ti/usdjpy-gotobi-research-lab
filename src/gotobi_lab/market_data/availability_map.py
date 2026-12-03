
"""Stratified, read-only historical availability map for Dukascopy USDJPY."""
from __future__ import annotations

import csv
import json
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

from gotobi_lab.market_data.format_probe import (
    PROBE_HOURS,
    Fetch,
    _fetch,
    probe_date,
)
from gotobi_lab.market_data.session_calendar import classify_utc_date

MAP_VERSION = "1.3.4"

# Representative dates across the historical eras. These are samples,
# not an exhaustive list of all dates in each year.
DEFAULT_SAMPLE_DATES = (
    "2003-06-02",
    "2004-01-05",
    "2008-01-07",
    "2013-01-07",
    "2018-01-08",
    "2023-01-09",
    "2026-11-30",
)


def _date_category(result: dict[str, Any]) -> str:
    """Classify evidence without interpreting transient failures as absence."""
    daily_status = result["daily"]["status"]
    hourly = result["hourly_samples"]

    if result["format_conclusion"] == "weekly_market_closed_not_probed":
        return "weekly_market_closed"

    if daily_status == "success":
        return "daily_available"

    if daily_status == "not_found":
        hourly_success = any(row["status"] == "success" for row in hourly)
        hourly_not_found = bool(hourly) and all(
            row["status"] == "not_found" for row in hourly
        )

        if hourly_success:
            return "daily_404_hourly_available"
        if hourly_not_found:
            return "sampled_endpoints_404"
        return "daily_404_hourly_inconclusive"

    if daily_status == "transient_failure":
        return "daily_transient_failure"

    if daily_status == "empty":
        return "daily_empty"

    if daily_status == "invalid":
        return "daily_invalid"

    return "daily_unverified"


def _closed_date_result(day: date, session: dict[str, Any]) -> dict[str, Any]:
    """Represent a fully closed UTC date without contacting the provider."""
    return {
        "date_utc": day.isoformat(),
        "session": session,
        "daily": {
            "status": "not_probed_weekly_market_closed",
            "http_status": None,
            "error": None,
            "sha256": None,
            "compressed_bytes": 0,
            "record_count": 0,
        },
        "hourly_samples": [],
        "daily_hourly_comparisons": [],
        "format_conclusion": "weekly_market_closed_not_probed",
        "availability_category": "weekly_market_closed",
        "backtest_eligible": False,
    }


def _summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    daily_statuses: Counter[str] = Counter()
    hourly_statuses: Counter[str] = Counter()
    categories: Counter[str] = Counter()
    comparisons = []
    by_year: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for result in results:
        daily_statuses[result["daily"]["status"]] += 1
        categories[result["availability_category"]] += 1
        hourly_statuses.update(
            row["status"] for row in result["hourly_samples"]
        )
        comparisons.extend(result["daily_hourly_comparisons"])
        by_year[result["date_utc"][:4]].append(result)

    year_summary = {}

    for year, rows in sorted(by_year.items()):
        year_daily = Counter(row["daily"]["status"] for row in rows)
        year_summary[year] = {
            "sampled_date_count": len(rows),
            "daily_status_counts": dict(sorted(year_daily.items())),
            "daily_available_dates": sum(
                row["daily"]["status"] == "success" for row in rows
            ),
            "hourly_available_dates": sum(
                any(
                    sample["status"] == "success"
                    for sample in row["hourly_samples"]
                )
                for row in rows
            ),
            "transient_daily_failures": year_daily["transient_failure"],
            "daily_404_count": year_daily["not_found"],
            # A small sample can never prove an entire year is absent.
            "absence_of_entire_year_proven": False,
        }

    return {
        "sampled_date_count": len(results),
        "weekly_market_closed_date_count": categories["weekly_market_closed"],
        "expected_fx_session_sample_count": (
            len(results) - categories["weekly_market_closed"]
        ),
        "daily_status_counts": dict(sorted(daily_statuses.items())),
        "hourly_status_counts": dict(sorted(hourly_statuses.items())),
        "availability_category_counts": dict(sorted(categories.items())),
        "daily_available_date_count": categories["daily_available"],
        "daily_404_date_count": (
            categories["daily_404_hourly_available"]
            + categories["daily_404_hourly_inconclusive"]
            + categories["sampled_endpoints_404"]
        ),
        "daily_transient_failure_count": categories["daily_transient_failure"],
        "dates_with_hourly_success": sum(
            any(
                sample["status"] == "success"
                for sample in row["hourly_samples"]
            )
            for row in results
        ),
        "overlap_comparison_count": len(comparisons),
        "overlap_match_count": sum(
            item["exact_match"] for item in comparisons
        ),
        "overlap_mismatch_count": sum(
            not item["exact_match"] for item in comparisons
        ),
        "all_observed_overlaps_match": (
            all(item["exact_match"] for item in comparisons)
            if comparisons else None
        ),
        "by_year": year_summary,
        "backtest_eligible": False,
    }


def _csv_rows(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []

    for result in results:
        hourly = result["hourly_samples"]
        comparisons = result["daily_hourly_comparisons"]

        rows.append({
            "date_utc": result["date_utc"],
            "year": result["date_utc"][:4],
            "weekday_utc": result["session"]["weekday_utc"],
            "session_class": result["session"]["session_class"],
            "expected_fx_open_minutes": (
                result["session"]["expected_fx_open_minutes"]
            ),
            "daily_status": result["daily"]["status"],
            "daily_http_status": result["daily"].get("http_status"),
            "daily_record_count": result["daily"].get("record_count", 0),
            "hourly_endpoint_count": len(hourly),
            "hourly_success_count": sum(
                row["status"] == "success" for row in hourly
            ),
            "hourly_404_count": sum(
                row["status"] == "not_found" for row in hourly
            ),
            "hourly_transient_failure_count": sum(
                row["status"] == "transient_failure" for row in hourly
            ),
            "overlap_comparison_count": len(comparisons),
            "overlap_match_count": sum(
                row["exact_match"] for row in comparisons
            ),
            "overlap_mismatch_count": sum(
                not row["exact_match"] for row in comparisons
            ),
            "availability_category": result["availability_category"],
            "format_conclusion": result["format_conclusion"],
            "backtest_eligible": False,
        })

    return rows


def run_availability_map(
    dates: list[date],
    output_dir: Path,
    fetch: Fetch = _fetch,
    delay_seconds: float = 1.5,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Probe representative dates and write JSON/CSV evidence reports.

    Fully closed weekly FX dates are classified without making HTTP requests.
    Other dates use the existing strict BI5 decoder and endpoint validation.
    No production database is opened or modified.
    """
    if not dates:
        raise ValueError("At least one sample date is required")

    if len(set(dates)) != len(dates):
        raise ValueError("Sample dates must be unique")

    if delay_seconds < 0:
        raise ValueError("delay_seconds cannot be negative")

    results = []

    for day in dates:
        session = classify_utc_date(day)

        if not session["provider_data_expected"]:
            result = _closed_date_result(day, session)
        else:
            result = probe_date(
                day,
                fetch=fetch,
                delay=delay_seconds,
            )
            result["session"] = session
            result["availability_category"] = _date_category(result)

        results.append(result)

        if delay_seconds:
            sleep(delay_seconds)

    output_dir.mkdir(parents=True, exist_ok=True)

    summary = _summarize(results)

    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "availability_map_version": MAP_VERSION,
        "provider": "Dukascopy USDJPY",
        "probe_hours_utc": list(PROBE_HOURS),
        "sampling_method": "stratified_representative_dates",
        "dates": results,
        "summary": summary,
        "policy": {
            "production_database_read": False,
            "production_database_modified": False,
            "fully_closed_fx_dates_probed": False,
            "http_404_scope": "exact_endpoint_and_date_only",
            "transient_failures_mean_data_absent": False,
            "absence_of_entire_year_proven": False,
            "backtest_eligible": False,
            "live_orders_enabled": False,
        },
        "limitations": [
            "This is a representative-date sample, not an exhaustive daily history audit.",
            "A successful date proves availability only for that date and endpoint.",
            "A 404 applies only to the exact endpoint and date tested.",
            "Timeouts, connection errors, HTTP 429 and HTTP 5xx are inconclusive.",
            "Five hourly samples do not establish complete 24-hour coverage.",
            "Exact daily/hourly equality applies only to successful overlapping samples.",
            "The FX session calendar is conventional and does not guarantee provider uptime.",
            "No production database is read or modified.",
            "No date is approved for backtesting by this workflow.",
        ],
    }

    json_path = output_dir / "dukascopy_availability_map.json"
    csv_path = output_dir / "dukascopy_availability_by_date.csv"

    json_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    rows = _csv_rows(results)
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=list(rows[0]),
        )
        writer.writeheader()
        writer.writerows(rows)

    return report

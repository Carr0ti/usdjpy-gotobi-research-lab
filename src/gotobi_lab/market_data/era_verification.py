"""Focused read-only verification of early Dukascopy history and 2026 daily access."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Callable

from gotobi_lab.market_data.format_probe import Fetch, run_probe

EARLY_HISTORY_DATES = (
    "2003-01-06",
    "2003-06-02",
    "2003-12-01",
    "2004-01-05",
    "2004-06-07",
)
DAILY_RECHECK_DATES = (
    "2026-11-27",
    "2026-11-30",
)
DEFAULT_DATES = EARLY_HISTORY_DATES + DAILY_RECHECK_DATES


def default_probe_dates() -> list[date]:
    """Return the focused date set, preserving the declared order."""
    return [date.fromisoformat(value) for value in DEFAULT_DATES]


def _date_map(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["date_utc"]: row for row in report["dates"]}


def run_era_verification(
    output: Path,
    delay: float = 0.2,
    fetch: Fetch | None = None,
    days: list[date] | None = None,
) -> dict[str, Any]:
    """Run focused probes and add explicit historical-era interpretation."""
    selected = days if days is not None else default_probe_dates()
    if not selected:
        raise ValueError("At least one verification date is required")
    if len(set(selected)) != len(selected):
        raise ValueError("Verification dates must be unique")

    if fetch is None:
        report = run_probe(selected, output, delay=delay)
    else:
        report = run_probe(selected, output, delay=delay, fetch=fetch)

    by_date = _date_map(report)
    early_dates = [value for value in EARLY_HISTORY_DATES if value in by_date]
    recheck_dates = [value for value in DAILY_RECHECK_DATES if value in by_date]

    early_rows = [by_date[value] for value in early_dates]
    recheck_rows = [by_date[value] for value in recheck_dates]

    def layout_evidence(rows: list[dict[str, Any]]) -> dict[str, Any]:
        daily_success = sum(row["daily"]["status"] == "success" for row in rows)
        hourly_success_dates = sum(
            any(sample["status"] == "success" for sample in row["hourly_samples"])
            for row in rows
        )
        transient_dates = sum(
            row["format_conclusion"] == "provider_unavailable_or_transient"
            for row in rows
        )
        exact = [
            item
            for row in rows
            for item in row["daily_hourly_comparisons"]
        ]
        return {
            "sampled_date_count": len(rows),
            "daily_success_dates": daily_success,
            "dates_with_hourly_success": hourly_success_dates,
            "dates_with_transient_or_unavailable_results": transient_dates,
            "overlap_comparison_count": len(exact),
            "overlap_match_count": sum(item["exact_match"] for item in exact),
            "overlap_mismatch_count": sum(not item["exact_match"] for item in exact),
            "verified_layouts": sorted(
                ({"daily"} if daily_success else set())
                | ({"hourly"} if hourly_success_dates else set())
            ),
            "absence_of_entire_era_proven": False,
        }

    report["probe_version"] = "1.3.2"
    report["verification_scope"] = {
        "early_history_2003_2004": {
            "dates": early_dates,
            "evidence": layout_evidence(early_rows),
        },
        "daily_endpoint_recheck_2026": {
            "dates": recheck_dates,
            "evidence": layout_evidence(recheck_rows),
        },
    }
    report["interpretation_rules"] = [
        "A successful daily or hourly response proves availability only for that exact sampled date and endpoint.",
        "A 404 applies only to the exact sampled endpoint; it does not prove an entire year or historical era is absent.",
        "Timeouts, connection errors, HTTP 429, and HTTP 5xx are transient or inconclusive, not evidence of missing history.",
        "Hourly success while the daily endpoint is transient does not establish that the date is hourly-only.",
        "Daily/hourly equivalence is established only for the exact sampled hours that overlap successfully.",
        "This verification does not download complete trading days or approve historical data for backtesting.",
    ]
    report["backtest_eligible"] = False
    report["summary"]["backtest_eligible"] = False

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report

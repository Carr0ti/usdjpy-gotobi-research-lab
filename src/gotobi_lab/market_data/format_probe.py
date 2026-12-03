"""Read-only Dukascopy BI5 layout compatibility probe across historical eras.

The probe classifies transport outcomes separately from valid, empty, and
malformed BI5 payloads. It never writes to the production historical DB.
"""
from __future__ import annotations

import hashlib
import json
import lzma
import struct
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

import requests

from gotobi_lab.market_data.historical import _daily_url, _hourly_url
from gotobi_lab.market_data.smoke import MarketDataError, _request_with_retries

RECORD = struct.Struct(">IIIff")
POINT_VALUE = 1000.0
PROBE_HOURS = (0, 6, 12, 18, 21)
TRANSIENT_HTTP_STATUSES = {408, 425, 429, 500, 502, 503, 504}

Fetch = Callable[[str], tuple[bytes | None, int | None, str | None]]


def _fetch(url: str) -> tuple[bytes | None, int | None, str | None]:
    """Fetch with the project's bounded retry policy; preserve final HTTP status."""
    try:
        response = _request_with_retries(url)
    except (MarketDataError, requests.RequestException) as exc:
        return None, None, f"{type(exc).__name__}: {exc}"
    if response.status_code != 200:
        return None, response.status_code, f"HTTP {response.status_code}"
    if not response.content:
        return None, 200, "HTTP 200 with empty body"
    return response.content, 200, None


def _decode_raw(payload: bytes, layout: str) -> list[tuple[int, int, int, float, float]]:
    """Decode and strictly validate daily or hourly BI5 records."""
    try:
        raw = lzma.decompress(payload)
    except (lzma.LZMAError, EOFError, ValueError) as exc:
        raise MarketDataError("Unable to decompress BI5 payload") from exc
    if len(raw) % RECORD.size:
        raise MarketDataError(f"Invalid record byte length: {len(raw)}")
    rows: list[tuple[int, int, int, float, float]] = []
    previous = -1
    max_offset = 86_400_000 if layout == "daily" else 3_600_000
    for offset in range(0, len(raw), RECORD.size):
        ms, ask_raw, bid_raw, ask_vol, bid_vol = RECORD.unpack_from(raw, offset)
        ask, bid = ask_raw / POINT_VALUE, bid_raw / POINT_VALUE
        if ms >= max_offset:
            raise MarketDataError(f"{layout} BI5 offset out of range: {ms}")
        if ms < previous:
            raise MarketDataError("Non-monotonic BI5 offsets")
        if ask <= 0 or bid <= 0 or bid > ask or ask_vol < 0 or bid_vol < 0:
            raise MarketDataError("Invalid quote or volume in BI5")
        previous = ms
        rows.append((ms, ask_raw, bid_raw, ask_vol, bid_vol))
    return rows


def _utc_hour_rows(daily_rows: list[tuple], hour: int) -> list[tuple]:
    lo, hi = hour * 3_600_000, (hour + 1) * 3_600_000
    return [(row[0] - lo, *row[1:]) for row in daily_rows if lo <= row[0] < hi]


def _classify_outcome(
    payload: bytes | None, http_status: int | None, error: str | None
) -> str:
    if payload is not None:
        return "success"
    if http_status == 404:
        return "not_found"
    if http_status == 200:
        return "empty"
    if http_status in TRANSIENT_HTTP_STATUSES or http_status is None:
        return "transient_failure"
    return "failed"


def _source_record(
    payload: bytes | None, http_status: int | None, error: str | None
) -> dict[str, Any]:
    return {
        "http_status": http_status,
        "status": _classify_outcome(payload, http_status, error),
        "sha256": None,
        "compressed_bytes": 0,
        "record_count": 0,
        "error": error,
    }


def _validate_source(
    record: dict[str, Any], payload: bytes | None, layout: str
) -> list[tuple] | None:
    if payload is None:
        return None
    try:
        rows = _decode_raw(payload, layout)
    except (MarketDataError, ValueError, TypeError, lzma.LZMAError) as exc:
        record.update({"status": "invalid", "error": f"{type(exc).__name__}: {exc}"})
        return None
    if not rows:
        record.update({"status": "empty", "error": "Valid BI5 payload contains zero records"})
        return None
    record.update({
        "status": "success",
        "sha256": hashlib.sha256(payload).hexdigest(),
        "compressed_bytes": len(payload),
        "record_count": len(rows),
        "error": None,
    })
    return rows


def _date_conclusion(daily: dict[str, Any], samples: list[dict[str, Any]],
                     comparisons: list[dict[str, Any]]) -> str:
    daily_ok = daily["status"] == "success"
    hourly_ok = any(item["status"] == "success" for item in samples)
    all_not_found = daily["status"] == "not_found" and all(
        item["status"] == "not_found" for item in samples
    )
    if comparisons and any(not item["exact_match"] for item in comparisons):
        return "daily_hourly_mismatch_for_sampled_hours"
    if daily_ok and hourly_ok and comparisons and all(
        item["exact_match"] for item in comparisons
    ):
        return "daily_and_hourly_equivalent_for_sampled_hours"
    if daily_ok and hourly_ok:
        return "daily_and_hourly_both_available_overlap_unverified"
    if daily_ok:
        return "daily_only_verified_hourly_samples_not_verified"
    if daily["status"] == "not_found" and hourly_ok:
        return "hourly_only_verified_daily_endpoint_not_found"
    if all_not_found:
        return "not_found_for_sampled_date_only"
    if daily["status"] == "transient_failure" or any(
        item["status"] == "transient_failure" for item in samples
    ):
        return "provider_unavailable_or_transient"
    return "unverified"


def probe_date(day: date, fetch: Fetch = _fetch, delay: float = 0.15) -> dict[str, Any]:
    """Probe one date; sample daily against five hourly buckets where possible."""
    daily_payload, daily_http, daily_error = fetch(_daily_url(day))
    daily_record = _source_record(daily_payload, daily_http, daily_error)
    daily_rows = _validate_source(daily_record, daily_payload, "daily")
    samples: list[dict[str, Any]] = []
    comparisons: list[dict[str, Any]] = []

    for hour in PROBE_HOURS:
        payload, http_status, error = fetch(_hourly_url(day, hour))
        sample = _source_record(payload, http_status, error)
        sample.update({
            "hour_utc": hour,
            "daily_record_count": None,
            "records_match_daily": None,
        })
        hourly_rows = _validate_source(sample, payload, "hourly")
        if hourly_rows is not None and daily_rows is not None:
            daily_hour = _utc_hour_rows(daily_rows, hour)
            exact = hourly_rows == daily_hour
            sample["daily_record_count"] = len(daily_hour)
            sample["records_match_daily"] = exact
            comparisons.append({
                "hour_utc": hour,
                "hourly_count": len(hourly_rows),
                "daily_count": len(daily_hour),
                "exact_match": exact,
            })
        samples.append(sample)
        if delay:
            time.sleep(delay)

    conclusion = _date_conclusion(daily_record, samples, comparisons)
    return {
        "date_utc": day.isoformat(),
        "daily": daily_record,
        "hourly_samples": samples,
        "daily_hourly_comparisons": comparisons,
        "format_conclusion": conclusion,
        "backtest_eligible": False,
    }


def _summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    conclusions = Counter(item["format_conclusion"] for item in results)
    daily_statuses = Counter(item["daily"]["status"] for item in results)
    hourly_statuses: Counter[str] = Counter()
    for item in results:
        hourly_statuses.update(sample["status"] for sample in item["hourly_samples"])
    comparisons = [
        comparison
        for item in results
        for comparison in item["daily_hourly_comparisons"]
    ]
    by_year: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in results:
        by_year[item["date_utc"][:4]].append(item)
    year_summary = {}
    for year, rows in sorted(by_year.items()):
        year_summary[year] = {
            "sampled_date_count": len(rows),
            "daily_status_counts": dict(sorted(Counter(
                row["daily"]["status"] for row in rows
            ).items())),
            "hourly_status_counts": dict(sorted(Counter(
                sample["status"] for row in rows for sample in row["hourly_samples"]
            ).items())),
            "conclusion_counts": dict(sorted(Counter(
                row["format_conclusion"] for row in rows
            ).items())),
            "verified_layout_evidence": sorted({
                "daily" for row in rows if row["daily"]["status"] == "success"
            } | {
                "hourly" for row in rows if any(
                    sample["status"] == "success" for sample in row["hourly_samples"]
                )
            }),
            "absence_of_entire_year_proven": False,
        }
    return {
        "date_count": len(results),
        "daily_status_counts": dict(sorted(daily_statuses.items())),
        "hourly_sample_status_counts": dict(sorted(hourly_statuses.items())),
        "daily_success_count": daily_statuses["success"],
        "daily_404_count": daily_statuses["not_found"],
        "dates_with_any_successful_hourly_sample": sum(
            any(sample["status"] == "success" for sample in row["hourly_samples"])
            for row in results
        ),
        "sampled_overlap_comparison_count": len(comparisons),
        "sampled_overlap_match_count": sum(item["exact_match"] for item in comparisons),
        "sampled_overlap_mismatch_count": sum(not item["exact_match"] for item in comparisons),
        "all_sampled_overlaps_match": (
            all(item["exact_match"] for item in comparisons) if comparisons else None
        ),
        "date_conclusion_counts": dict(sorted(conclusions.items())),
        "by_year": year_summary,
        "backtest_eligible": False,
    }


def run_probe(
    days: list[date], output: Path, delay: float = 0.15, fetch: Fetch = _fetch
) -> dict[str, Any]:
    if not days:
        raise ValueError("At least one probe date is required")
    if delay < 0:
        raise ValueError("delay cannot be negative")
    if len(set(days)) != len(days):
        raise ValueError("Probe dates must be unique")
    results = []
    for day in days:
        results.append(probe_date(day, fetch=fetch, delay=delay))
        if delay:
            time.sleep(delay)
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "probe_version": "1.3.1",
        "provider": "Dukascopy USDJPY",
        "probe_hours_utc": list(PROBE_HOURS),
        "dates": results,
        "summary": _summarize(results),
        "limitations": [
            "Only the configured UTC hours are sampled, not all 24 hours.",
            "A successful probe validates sampled dates and hours only; it does not prove every year uses the same layout.",
            "HTTP 404 applies only to the exact sampled endpoint and date; it does not prove an entire year or era is absent.",
            "HTTP 429/5xx, timeouts, and connection errors are transient or inconclusive, not evidence of missing data.",
            "Exact daily/hourly equivalence is established only for the sampled overlapping hours.",
            "No downloaded probe data is inserted into the production historical database.",
            "All results remain ineligible for backtesting until separate coverage and quality approval.",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report

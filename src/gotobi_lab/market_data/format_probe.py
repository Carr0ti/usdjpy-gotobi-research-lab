"""Read-only Dukascopy BI5 layout compatibility probe across eras."""
from __future__ import annotations

import hashlib
import json
import lzma
import struct
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

import requests

from gotobi_lab.market_data.historical import _daily_url, _hourly_url
from gotobi_lab.market_data.smoke import MarketDataError, _request_with_retries

RECORD = struct.Struct(">IIIff")
POINT_VALUE = 1000.0
PROBE_HOURS = (0, 6, 12, 18, 21)

Fetch = Callable[[str], tuple[bytes | None, int | None, str | None]]


def _fetch(url: str) -> tuple[bytes | None, int | None, str | None]:
    try:
        response = _request_with_retries(url)
    except (MarketDataError, requests.RequestException) as exc:
        return None, None, f"{type(exc).__name__}: {exc}"
    if response.status_code == 404:
        return None, 404, "HTTP 404"
    if response.status_code != 200:
        return None, response.status_code, f"HTTP {response.status_code}"
    if not response.content:
        return None, 200, "HTTP 200 with empty body"
    return response.content, 200, None


def _decode_raw(payload: bytes, layout: str) -> list[tuple[int, int, int, float, float]]:
    try:
        raw = lzma.decompress(payload)
    except (lzma.LZMAError, EOFError, ValueError) as exc:
        raise MarketDataError("Unable to decompress BI5 payload") from exc
    if len(raw) % RECORD.size:
        raise MarketDataError(f"Invalid record byte length: {len(raw)}")
    rows = []
    previous = -1
    for offset in range(0, len(raw), RECORD.size):
        ms, ask_raw, bid_raw, ask_vol, bid_vol = RECORD.unpack_from(raw, offset)
        ask, bid = ask_raw / POINT_VALUE, bid_raw / POINT_VALUE
        max_offset = 86_400_000 if layout == "daily" else 3_600_000
        if ms >= max_offset:
            raise MarketDataError(f"{layout} BI5 offset out of range: {ms}")
        if ms < previous:
            raise MarketDataError("Non-monotonic BI5 offsets")
        if ask <= 0 or bid <= 0 or bid > ask or ask_vol < 0 or bid_vol < 0:
            raise MarketDataError("Invalid quote or volume in BI5")
        previous = ms
        rows.append((ms, ask_raw, bid_raw, ask_vol, bid_vol))
    return rows


def _utc_hour_rows(daily_rows, hour: int):
    lo, hi = hour * 3_600_000, (hour + 1) * 3_600_000
    return [(row[0] - lo, *row[1:]) for row in daily_rows if lo <= row[0] < hi]


def probe_date(day: date, fetch: Fetch = _fetch, delay: float = 0.15) -> dict[str, Any]:
    """Probe one date; sample daily against five hourly buckets where possible."""
    daily_url = _daily_url(day)
    daily_payload, daily_http, daily_error = fetch(daily_url)
    result: dict[str, Any] = {
        "date_utc": day.isoformat(),
        "daily": {"http_status": daily_http, "status": "failed", "sha256": None,
                   "compressed_bytes": 0, "record_count": 0, "error": daily_error},
        "hourly_samples": [],
        "daily_hourly_comparisons": [],
        "format_conclusion": "unverified",
        "backtest_eligible": False,
    }
    daily_rows = None
    if daily_payload is not None:
        try:
            daily_rows = _decode_raw(daily_payload, "daily")
            result["daily"].update({
                "status": "success", "sha256": hashlib.sha256(daily_payload).hexdigest(),
                "compressed_bytes": len(daily_payload), "record_count": len(daily_rows),
                "error": None,
            })
        except Exception as exc:
            result["daily"].update({"status": "invalid", "error": f"{type(exc).__name__}: {exc}"})

    for hour in PROBE_HOURS:
        url = _hourly_url(day, hour)
        payload, http_status, error = fetch(url)
        sample = {"hour_utc": hour, "http_status": http_status, "status": "failed",
                  "sha256": None, "compressed_bytes": 0, "record_count": 0,
                  "daily_record_count": None, "records_match_daily": None, "error": error}
        if payload is not None:
            try:
                hourly_rows = _decode_raw(payload, "hourly")
                sample.update({"status": "success", "sha256": hashlib.sha256(payload).hexdigest(),
                               "compressed_bytes": len(payload), "record_count": len(hourly_rows),
                               "error": None})
                if daily_rows is not None:
                    daily_hour = _utc_hour_rows(daily_rows, hour)
                    sample["daily_record_count"] = len(daily_hour)
                    sample["records_match_daily"] = hourly_rows == daily_hour
                    result["daily_hourly_comparisons"].append({
                        "hour_utc": hour,
                        "hourly_count": len(hourly_rows),
                        "daily_count": len(daily_hour),
                        "exact_match": hourly_rows == daily_hour,
                    })
            except Exception as exc:
                sample.update({"status": "invalid", "error": f"{type(exc).__name__}: {exc}"})
        result["hourly_samples"].append(sample)
        if delay:
            time.sleep(delay)

    valid_hours = sum(item["status"] == "success" for item in result["hourly_samples"])
    if daily_rows is not None and valid_hours:
        comparisons = result["daily_hourly_comparisons"]
        result["format_conclusion"] = (
            "daily_and_hourly_equivalent_for_sampled_hours"
            if comparisons and all(item["exact_match"] for item in comparisons)
            else "daily_and_hourly_differ_or_partial_for_sampled_hours"
        )
    elif daily_http == 404 and valid_hours:
        result["format_conclusion"] = "legacy_hourly_available_daily_404"
    elif daily_rows is not None:
        result["format_conclusion"] = "daily_available_hourly_samples_unavailable"
    return result


def run_probe(days: list[date], output: Path, delay: float = 0.15,
              fetch: Fetch = _fetch) -> dict[str, Any]:
    if not days:
        raise ValueError("At least one probe date is required")
    if delay < 0:
        raise ValueError("delay cannot be negative")
    results = []
    for day in days:
        results.append(probe_date(day, fetch=fetch, delay=delay))
        if delay:
            time.sleep(delay)
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "probe_version": "1.0",
        "provider": "Dukascopy USDJPY",
        "probe_hours_utc": list(PROBE_HOURS),
        "dates": results,
        "summary": {
            "date_count": len(results),
            "daily_success_count": sum(item["daily"]["status"] == "success" for item in results),
            "daily_404_count": sum(item["daily"]["http_status"] == 404 for item in results),
            "legacy_hourly_available_date_count": sum(
                any(hour["status"] == "success" for hour in item["hourly_samples"])
                for item in results
            ),
            "sampled_overlap_comparison_count": sum(
                len(item["daily_hourly_comparisons"]) for item in results
            ),
            "all_sampled_overlaps_match": (
                all(
                    comparison["exact_match"]
                    for item in results for comparison in item["daily_hourly_comparisons"]
                )
                if any(item["daily_hourly_comparisons"] for item in results)
                else None
            ),
            "backtest_eligible": False,
        },
        "limitations": [
            "Only the configured UTC hours are sampled, not all 24 hours.",
            "A successful probe validates the sampled dates and hours only; it does not prove every year uses the same layout.",
            "HTTP 404 is evidence that a sampled endpoint was not found, not proof that all dates in that era are absent.",
            "No downloaded probe data is inserted into the production historical database.",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report

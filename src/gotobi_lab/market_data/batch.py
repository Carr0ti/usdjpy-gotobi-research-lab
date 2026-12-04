"""Resumable, checkpointed batch orchestration for Dukascopy USDJPY data."""
from __future__ import annotations

import csv
import json
import sqlite3
import time
from collections import Counter, defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import requests

from gotobi_lab.market_data.historical import (
    _hourly_url,
    _set_day_status,
    connect_database,
    day_coverage,
    download_day,
    export_report,
)

BATCH_VERSION = "1.6"
REQUEST_TIMEOUT = (5, 8)
USER_AGENT = "USDJPY-Gotobi-Research-Lab/1.6"
LEGACY_HOURLY_WORKERS = 6

RETRYABLE_DAY_STATUSES = {
    "daily_request_failed",
    "daily_invalid",
    "daily_empty_unverified",
    "daily_unverified",
    "legacy_hourly_failed",
}


def iter_dates(start: date, end: date):
    """Yield inclusive UTC calendar dates."""
    if end < start:
        raise ValueError("end must be on or after start")
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def is_expected_fx_session_date(day: date) -> bool:
    """Skip Saturdays; Sundays are partial FX sessions."""
    return day.weekday() != 5


def fetch_payload_once(
    url: str,
) -> tuple[bytes | None, str, int | None, str | None]:
    """Make one bounded request; retry failures in a later workflow run."""
    try:
        response = requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        return None, "failed", None, f"{type(exc).__name__}: {exc}"

    code = response.status_code
    if code == 404:
        return None, "not_found", code, "HTTP 404"
    if code != 200:
        return None, "failed", code, f"HTTP {code}"
    if not response.content:
        return None, "empty", code, "HTTP 200 with an empty response body"
    return response.content, "downloaded", code, None


def make_parallel_fetcher(
    db: sqlite3.Connection,
    day: date,
    max_workers: int = LEGACY_HOURLY_WORKERS,
) -> tuple[
    Callable[[str], tuple[bytes | None, str, int | None, str | None]],
    Callable[[], None],
]:
    """Return a per-date fetcher that downloads pending legacy hours concurrently.

    The daily file is fetched normally. When the downloader first requests an
    hourly file after a daily 404, all uncached hourly files are submitted to a
    bounded thread pool. Results are returned in the downloader's normal order.
    Worker threads only perform HTTP requests; SQLite writes remain on the
    calling thread.
    """
    if max_workers < 1:
        raise ValueError("max_workers must be at least 1")

    executor: ThreadPoolExecutor | None = None
    futures: dict[str, Future] = {}

    def fetch(url: str):
        nonlocal executor

        if "/USDJPY/" not in url or "h_ticks.bi5" not in url:
            return fetch_payload_once(url)

        if executor is None:
            pending_hours = []

            for hour in range(24):
                cached = db.execute(
                    """
                    SELECT status
                    FROM dukascopy_v11_source_files
                    WHERE trading_date=? AND layout='hourly' AND hour_utc=?
                    """,
                    (day.isoformat(), hour),
                ).fetchone()

                if cached and cached["status"] in {
                    "success", "empty", "not_found"
                }:
                    continue

                pending_hours.append(hour)

            executor = ThreadPoolExecutor(
                max_workers=max_workers,
                thread_name_prefix="dukascopy-hour",
            )

            for hour in pending_hours:
                hourly_url = _hourly_url(day, hour)
                futures[hourly_url] = executor.submit(
                    fetch_payload_once, hourly_url
                )

        future = futures.get(url)
        if future is None:
            return fetch_payload_once(url)

        return future.result()

    def close() -> None:
        nonlocal executor
        if executor is not None:
            executor.shutdown(wait=True)
            executor = None

    return fetch, close


def is_day_pending(db: sqlite3.Connection, day: date) -> bool:
    """Return whether a date still needs downloading or retrying."""
    row = db.execute(
        """
        SELECT status
        FROM dukascopy_v11_days
        WHERE trading_date=?
        """,
        (day.isoformat(),),
    ).fetchone()

    if row is None:
        return True

    status = row["status"]
    if status == "success_daily":
        return False

    failed_sources = db.execute(
        """
        SELECT COUNT(*) AS n
        FROM dukascopy_v11_source_files
        WHERE trading_date=? AND status='failed'
        """,
        (day.isoformat(),),
    ).fetchone()["n"]

    if int(failed_sources) > 0:
        return True

    return status in RETRYABLE_DAY_STATUSES


def _date_has_attempt_record(
    db: sqlite3.Connection,
    day: date,
) -> bool:
    row = db.execute(
        """
        SELECT 1 FROM dukascopy_v11_days WHERE trading_date=?
        """,
        (day.isoformat(),),
    ).fetchone()
    return row is not None


def select_batch_dates(
    db: sqlite3.Connection,
    session_dates: list[date],
    max_session_days: int,
) -> tuple[list[date], int, int]:
    """Process never-attempted dates before retrying previous failures."""
    if max_session_days < 1:
        raise ValueError("max_session_days must be at least 1")

    pending = [day for day in session_dates if is_day_pending(db, day)]
    never_attempted = []
    previously_attempted = []

    for day in pending:
        if _date_has_attempt_record(db, day):
            previously_attempted.append(day)
        else:
            never_attempted.append(day)

    ordered = never_attempted + previously_attempted
    return ordered[:max_session_days], len(pending), len(never_attempted)


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def _write_csv(
    path: Path,
    fieldnames: list[str],
    rows: list[dict[str, Any]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _coverage_rows(
    db: sqlite3.Connection,
    session_dates: list[date],
) -> list[dict[str, Any]]:
    rows = []

    for day in session_dates:
        coverage = day_coverage(db, day)
        sources = coverage["source_files"]
        rows.append(
            {
                "date_utc": day.isoformat(),
                "status": coverage["status"],
                "source_layout": coverage["source_layout"] or "",
                "tick_count": coverage["tick_count"],
                "source_file_count": len(sources),
                "failed_source_file_count": sum(
                    item["status"] == "failed" for item in sources
                ),
                "pending": is_day_pending(db, day),
                "backtest_eligible": False,
            }
        )

    return rows


def _year_summary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for row in rows:
        grouped[row["date_utc"][:4]].append(row)

    output = []
    for year, year_rows in sorted(grouped.items()):
        statuses = Counter(row["status"] for row in year_rows)
        output.append(
            {
                "year": year,
                "expected_session_dates": len(year_rows),
                "completed_dates": sum(not row["pending"] for row in year_rows),
                "pending_dates": sum(row["pending"] for row in year_rows),
                "daily_success_dates": statuses["success_daily"],
                "legacy_partial_dates": statuses["legacy_hourly_partial"],
                "legacy_unavailable_dates": statuses[
                    "legacy_hourly_unavailable"
                ],
                "failed_dates": sum(
                    statuses[status] for status in RETRYABLE_DAY_STATUSES
                ),
                "total_ticks": sum(row["tick_count"] for row in year_rows),
            }
        )

    return output


def _write_checkpoint_reports(
    db: sqlite3.Connection,
    start: date,
    end: date,
    report_dir: Path,
    all_session_dates: list[date],
    selected_dates: list[date],
    pending_before: int,
    never_attempted_before: int,
    max_session_days: int,
    request_delay_seconds: float,
) -> dict[str, Any]:
    """Write reports after each processed date so progress is checkpointed."""
    report_dir.mkdir(parents=True, exist_ok=True)

    coverage = _coverage_rows(db, all_session_dates)
    pending_after = sum(row["pending"] for row in coverage)
    yearly = _year_summary(coverage)

    export_report(
        db,
        selected_dates,
        report_dir / "historical_download_report.json",
    )

    _write_csv(
        report_dir / "historical_batch_by_date.csv",
        [
            "date_utc", "status", "source_layout", "tick_count",
            "source_file_count", "failed_source_file_count",
            "pending", "backtest_eligible",
        ],
        coverage,
    )

    _write_csv(
        report_dir / "historical_batch_by_year.csv",
        [
            "year", "expected_session_dates", "completed_dates",
            "pending_dates", "daily_success_dates", "legacy_partial_dates",
            "legacy_unavailable_dates", "failed_dates", "total_ticks",
        ],
        yearly,
    )

    selected_rows = [day_coverage(db, day) for day in selected_dates]

    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "batch_version": BATCH_VERSION,
        "provider": "Dukascopy USDJPY",
        "requested_start_date": start.isoformat(),
        "requested_end_date": end.isoformat(),
        "session_calendar": (
            "Conventional global FX week; Saturdays skipped; "
            "Sundays treated as partial sessions."
        ),
        "selection_policy": (
            "Never-attempted dates are processed before previously "
            "attempted dates that remain pending."
        ),
        "max_session_days_per_run": max_session_days,
        "legacy_hourly_max_concurrent_requests": LEGACY_HOURLY_WORKERS,
        "request_timeout_seconds": {
            "connect": REQUEST_TIMEOUT[0],
            "read": REQUEST_TIMEOUT[1],
        },
        "request_attempts_per_file_per_run": 1,
        "delay_between_dates_seconds": request_delay_seconds,
        "expected_session_dates_in_range": len(all_session_dates),
        "pending_before_run": pending_before,
        "never_attempted_dates_before_run": never_attempted_before,
        "selected_dates_this_run": len(selected_dates),
        "pending_after_run": pending_after,
        "completed_dates_after_run": len(all_session_dates) - pending_after,
        "total_ticks_in_range": sum(row["tick_count"] for row in coverage),
        "backtest_eligible": False,
        "paper_trading_only": True,
        "live_orders_enabled": False,
        "selected_dates": selected_rows,
        "yearly_coverage": yearly,
        "limitations": [
            "A successful download does not automatically approve a date for backtesting.",
            "A daily HTTP 404 triggers the legacy hourly fallback.",
            "Pending legacy hourly files are fetched with bounded concurrency.",
            "Transient failures are retried after never-attempted dates have been processed.",
            "A fully closed Saturday is skipped; Sunday is a partial FX session.",
            "The weekly FX schedule is a conventional calendar, not a provider-uptime guarantee.",
            "Provider availability and historical data quality still require separate validation.",
        ],
    }

    _write_json(report_dir / "historical_batch_report.json", report)
    return report


def run_batch(
    start: date,
    end: date,
    database_path: Path,
    report_dir: Path,
    max_session_days: int = 20,
    request_delay_seconds: float = 0.5,
    downloader: Callable[..., dict[str, Any]] = download_day,
    fetch_payload: Callable[
        [str], tuple[bytes | None, str, int | None, str | None]
    ] | None = None,
) -> dict[str, Any]:
    """Download a bounded batch, prioritizing dates never attempted before."""
    if end < start:
        raise ValueError("end must be on or after start")
    if max_session_days < 1:
        raise ValueError("max_session_days must be at least 1")
    if request_delay_seconds < 0:
        raise ValueError("request_delay_seconds cannot be negative")

    all_session_dates = [
        day for day in iter_dates(start, end)
        if is_expected_fx_session_date(day)
    ]

    db = connect_database(database_path)

    try:
        selected_dates, pending_before, never_attempted_before = (
            select_batch_dates(db, all_session_dates, max_session_days)
        )

        processed_dates: list[date] = []
        report = _write_checkpoint_reports(
            db, start, end, report_dir, all_session_dates,
            processed_dates, pending_before, never_attempted_before,
            max_session_days, request_delay_seconds,
        )

        for index, day in enumerate(selected_dates, start=1):
            print(
                f"[{index}/{len(selected_dates)}] "
                f"Downloading USDJPY {day.isoformat()}",
                flush=True,
            )

            close_fetcher: Callable[[], None] | None = None

            try:
                if downloader is download_day:
                    if fetch_payload is None:
                        day_fetcher, close_fetcher = make_parallel_fetcher(
                            db, day
                        )
                    else:
                        day_fetcher = fetch_payload

                    result = downloader(
                        db,
                        day,
                        request_delay_seconds=0.0,
                        fetch_payload=day_fetcher,
                    )
                else:
                    result = downloader(
                        db,
                        day,
                        request_delay_seconds=0.0,
                    )
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                _set_day_status(
                    db, day, "daily_request_failed", "daily", 0, message
                )
                result = day_coverage(db, day) | {
                    "attempted_this_run": True,
                    "fallback_used": False,
                }
                print(
                    f"{day.isoformat()}: ERROR recorded: {message}",
                    flush=True,
                )
            finally:
                if close_fetcher is not None:
                    close_fetcher()

            processed_dates.append(day)

            print(
                f"{day.isoformat()}: {result['status']} | "
                f"ticks={result['tick_count']} | "
                f"layout={result.get('source_layout') or 'unknown'} | "
                f"fallback={result.get('fallback_used', False)}",
                flush=True,
            )

            report = _write_checkpoint_reports(
                db, start, end, report_dir, all_session_dates,
                processed_dates, pending_before, never_attempted_before,
                max_session_days, request_delay_seconds,
            )

            if request_delay_seconds and index < len(selected_dates):
                time.sleep(request_delay_seconds)

        print("")
        print("BATCH SUMMARY")
        print(f"Expected FX session dates: {report['expected_session_dates_in_range']}")
        print(f"Pending before run: {pending_before}")
        print(f"Never attempted before run: {never_attempted_before}")
        print(f"Processed this run: {len(processed_dates)}")
        print(f"Pending after run: {report['pending_after_run']}")
        print(f"Accumulated ticks: {report['total_ticks_in_range']}")
        print("Backtest eligibility: DISABLED")

        if report["pending_after_run"]:
            print("Run this workflow again with the same date range to continue.")
        else:
            print("All expected session dates in the requested range are terminal.")

        return report

    finally:
        db.close()

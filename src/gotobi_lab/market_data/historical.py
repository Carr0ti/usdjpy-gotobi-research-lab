
"""Daily-first, resumable Dukascopy USDJPY historical downloader.

Pipeline v1.2:
- Reuses confirmed daily 404 responses.
- Reuses successful, empty and not-found legacy hourly results.
- Retries failed requests on later runs.
- Preserves original compressed BI5 files and SHA-256 hashes.
- Reports accumulated tick counts rather than only newly downloaded ticks.

Existing v1.1 SQLite tables are deliberately retained for compatibility.
No downloaded day is automatically declared backtest eligible.
"""
from __future__ import annotations

import hashlib
import json
import lzma
import sqlite3
import struct
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import requests

from gotobi_lab.market_data.smoke import (
    DUKASCOPY_BASE,
    MarketDataError,
    _request_with_retries,
)

PIPELINE_VERSION = "1.2"
DECODER_VERSION = "dukascopy-bi5-daily-first-v1"
RECORD = struct.Struct(">IIIff")
POINT_VALUE = 1000.0
USER_AGENT = "USDJPY-Gotobi-Research-Lab/1.2"

FetchPayload = Callable[
    [str], tuple[bytes | None, str, int | None, str | None]
]


def connect_database(path: Path) -> sqlite3.Connection:
    """Open the research database and create compatible v1.1 tables."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS dukascopy_v11_days (
          trading_date TEXT PRIMARY KEY,
          status TEXT NOT NULL,
          source_layout TEXT,
          tick_count INTEGER NOT NULL DEFAULT 0,
          last_attempt_utc TEXT NOT NULL,
          decoder_version TEXT NOT NULL,
          error TEXT
        );

        CREATE TABLE IF NOT EXISTS dukascopy_v11_source_files (
          trading_date TEXT NOT NULL,
          layout TEXT NOT NULL CHECK(layout IN ('daily','hourly')),
          hour_utc INTEGER NOT NULL DEFAULT -1,
          status TEXT NOT NULL,
          http_status INTEGER,
          source_url TEXT NOT NULL,
          sha256 TEXT,
          compressed_bytes INTEGER NOT NULL DEFAULT 0,
          record_count INTEGER NOT NULL DEFAULT 0,
          raw_bi5 BLOB,
          error TEXT,
          last_attempt_utc TEXT NOT NULL,
          attempts INTEGER NOT NULL DEFAULT 1,
          PRIMARY KEY(trading_date, layout, hour_utc)
        );

        CREATE TABLE IF NOT EXISTS dukascopy_v11_ticks (
          trading_date TEXT NOT NULL,
          timestamp_ms INTEGER NOT NULL,
          hour_utc INTEGER NOT NULL CHECK(hour_utc BETWEEN 0 AND 23),
          bid REAL NOT NULL,
          ask REAL NOT NULL,
          bid_volume REAL NOT NULL,
          ask_volume REAL NOT NULL,
          source_layout TEXT NOT NULL,
          decoder_version TEXT NOT NULL,
          PRIMARY KEY(trading_date, timestamp_ms, source_layout)
        );

        CREATE INDEX IF NOT EXISTS idx_dukascopy_v11_ticks_timestamp
          ON dukascopy_v11_ticks(timestamp_ms);

        CREATE INDEX IF NOT EXISTS idx_dukascopy_v11_ticks_date_hour
          ON dukascopy_v11_ticks(trading_date, hour_utc);
        """
    )
    db.commit()
    return db


def _daily_url(day: date) -> str:
    """Dukascopy daily BI5 path; month is zero-indexed."""
    return (
        f"{DUKASCOPY_BASE}/USDJPY/{day.year}/"
        f"{day.month - 1:02d}/{day.day:02d}_ticks.bi5"
    )


def _hourly_url(day: date, hour: int) -> str:
    """Legacy hourly BI5 path; month is zero-indexed."""
    return (
        f"{DUKASCOPY_BASE}/USDJPY/{day.year}/"
        f"{day.month - 1:02d}/{day.day:02d}/"
        f"{hour:02d}h_ticks.bi5"
    )


def _download_payload(url: str) -> tuple[bytes | None, str, int | None, str | None]:
    """Fetch one BI5 file without confusing network errors with HTTP 404."""
    try:
        response = _request_with_retries(url)
    except MarketDataError as exc:
        return None, "failed", None, f"{type(exc).__name__}: {exc}"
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


def decode_bi5(
    payload: bytes,
    trading_day: date,
    layout: str,
    hour: int | None = None,
) -> list[dict[str, Any]]:
    """Decode daily or legacy hourly BI5 ticks into UTC timestamp rows."""
    if layout not in {"daily", "hourly"}:
        raise ValueError("layout must be 'daily' or 'hourly'")
    if layout == "hourly" and (hour is None or not 0 <= hour <= 23):
        raise ValueError("hourly layout requires hour between 0 and 23")

    try:
        raw = lzma.decompress(payload)
    except (lzma.LZMAError, EOFError, ValueError) as exc:
        raise MarketDataError("Unable to decompress BI5 payload") from exc

    if len(raw) % RECORD.size:
        raise MarketDataError(
            f"Invalid BI5 record length: {len(raw)} bytes; "
            f"record size is {RECORD.size}"
        )
    if not raw:
        return []

    if layout == "daily":
        period_start = datetime.combine(
            trading_day, dt_time.min, tzinfo=timezone.utc
        )
        max_offset = 86_400_000
    else:
        period_start = datetime.combine(
            trading_day, dt_time(hour=hour), tzinfo=timezone.utc
        )
        max_offset = 3_600_000

    rows: list[dict[str, Any]] = []
    previous_offset = -1

    for position in range(0, len(raw), RECORD.size):
        offset_ms, ask_raw, bid_raw, ask_volume, bid_volume = (
            RECORD.unpack_from(raw, position)
        )

        if offset_ms >= max_offset:
            raise MarketDataError(
                f"{layout} BI5 timestamp offset out of range: {offset_ms}"
            )
        if offset_ms < previous_offset:
            raise MarketDataError("BI5 timestamps are not monotonically ordered")
        previous_offset = offset_ms

        ask = ask_raw / POINT_VALUE
        bid = bid_raw / POINT_VALUE

        if bid <= 0 or ask <= 0 or bid > ask:
            raise MarketDataError(
                f"Invalid or crossed USDJPY quote at record "
                f"{position // RECORD.size}"
            )
        if ask_volume < 0 or bid_volume < 0:
            raise MarketDataError("BI5 contains a negative tick volume")

        timestamp = period_start + timedelta(milliseconds=offset_ms)
        rows.append(
            {
                "timestamp_ms": int(timestamp.timestamp() * 1000),
                "hour_utc": timestamp.hour,
                "bid": bid,
                "ask": ask,
                "bid_volume": float(bid_volume),
                "ask_volume": float(ask_volume),
            }
        )

    return rows


def _save_source_file(
    db: sqlite3.Connection,
    day: date,
    layout: str,
    hour: int,
    status: str,
    url: str,
    payload: bytes | None = None,
    http_status: int | None = None,
    record_count: int = 0,
    error: str | None = None,
) -> None:
    digest = hashlib.sha256(payload).hexdigest() if payload else None
    now = datetime.now(timezone.utc).isoformat()

    with db:
        old = db.execute(
            """
            SELECT attempts FROM dukascopy_v11_source_files
            WHERE trading_date=? AND layout=? AND hour_utc=?
            """,
            (day.isoformat(), layout, hour),
        ).fetchone()
        attempts = int(old["attempts"]) + 1 if old else 1

        db.execute(
            """
            INSERT INTO dukascopy_v11_source_files
            (trading_date,layout,hour_utc,status,http_status,source_url,
             sha256,compressed_bytes,record_count,raw_bi5,error,
             last_attempt_utc,attempts)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(trading_date,layout,hour_utc) DO UPDATE SET
              status=excluded.status,
              http_status=excluded.http_status,
              source_url=excluded.source_url,
              sha256=excluded.sha256,
              compressed_bytes=excluded.compressed_bytes,
              record_count=excluded.record_count,
              raw_bi5=excluded.raw_bi5,
              error=excluded.error,
              last_attempt_utc=excluded.last_attempt_utc,
              attempts=excluded.attempts
            """,
            (
                day.isoformat(), layout, hour, status, http_status, url,
                digest, len(payload) if payload else 0, record_count,
                sqlite3.Binary(payload) if payload else None,
                error, now, attempts,
            ),
        )


def _save_ticks(
    db: sqlite3.Connection,
    day: date,
    layout: str,
    ticks: list[dict[str, Any]],
) -> None:
    with db:
        db.executemany(
            """
            INSERT OR REPLACE INTO dukascopy_v11_ticks
            (trading_date,timestamp_ms,hour_utc,bid,ask,bid_volume,
             ask_volume,source_layout,decoder_version)
            VALUES(?,?,?,?,?,?,?,?,?)
            """,
            [
                (
                    day.isoformat(), row["timestamp_ms"], row["hour_utc"],
                    row["bid"], row["ask"], row["bid_volume"],
                    row["ask_volume"], layout, DECODER_VERSION,
                )
                for row in ticks
            ],
        )


def _total_day_ticks(db: sqlite3.Connection, day: date) -> int:
    row = db.execute(
        """
        SELECT COUNT(*) AS n FROM dukascopy_v11_ticks
        WHERE trading_date=?
        """,
        (day.isoformat(),),
    ).fetchone()
    return int(row["n"])


def _set_day_status(
    db: sqlite3.Connection,
    day: date,
    status: str,
    layout: str | None,
    tick_count: int,
    error: str | None = None,
) -> None:
    with db:
        db.execute(
            """
            INSERT INTO dukascopy_v11_days
            (trading_date,status,source_layout,tick_count,last_attempt_utc,
             decoder_version,error)
            VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(trading_date) DO UPDATE SET
              status=excluded.status,
              source_layout=excluded.source_layout,
              tick_count=excluded.tick_count,
              last_attempt_utc=excluded.last_attempt_utc,
              decoder_version=excluded.decoder_version,
              error=excluded.error
            """,
            (
                day.isoformat(), status, layout, tick_count,
                datetime.now(timezone.utc).isoformat(),
                DECODER_VERSION, error,
            ),
        )


def _download_daily(
    db: sqlite3.Connection,
    day: date,
    fetch_payload: FetchPayload,
) -> tuple[str, int, str | None]:
    url = _daily_url(day)
    payload, status, http_status, error = fetch_payload(url)

    if status != "downloaded" or payload is None:
        _save_source_file(
            db, day, "daily", -1, status, url,
            http_status=http_status, error=error,
        )
        return status, 0, error

    try:
        ticks = decode_bi5(payload, day, "daily")
        if not ticks:
            message = "Decompressed daily file contains no records"
            _save_source_file(
                db, day, "daily", -1, "empty", url, payload,
                http_status, 0, message,
            )
            return "empty", 0, message

        _save_source_file(
            db, day, "daily", -1, "success", url,
            payload, http_status, len(ticks),
        )
        _save_ticks(db, day, "daily", ticks)
        return "success", len(ticks), None
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        _save_source_file(
            db, day, "daily", -1, "invalid", url,
            payload, http_status, 0, message,
        )
        return "invalid", 0, message


def _download_legacy_hours(
    db: sqlite3.Connection,
    day: date,
    fetch_payload: FetchPayload,
    delay: float,
) -> tuple[list[int], list[int], list[int]]:
    """Return successful, failed and attempted hours.

    Successful, empty and 404 hours are terminal cached results. Only failed
    hours are retried automatically on a later run.
    """
    successful: list[int] = []
    failed: list[int] = []
    attempted: list[int] = []

    for hour in range(24):
        cached = db.execute(
            """
            SELECT status FROM dukascopy_v11_source_files
            WHERE trading_date=? AND layout='hourly' AND hour_utc=?
            """,
            (day.isoformat(), hour),
        ).fetchone()

        if cached and cached["status"] in {"success", "empty", "not_found"}:
            if cached["status"] == "success":
                successful.append(hour)
            continue

        attempted.append(hour)
        url = _hourly_url(day, hour)

        try:
            payload, status, http_status, error = fetch_payload(url)

            if status != "downloaded" or payload is None:
                _save_source_file(
                    db, day, "hourly", hour, status, url,
                    http_status=http_status, error=error,
                )
                if status == "failed":
                    failed.append(hour)
            else:
                ticks = decode_bi5(payload, day, "hourly", hour)
                if not ticks:
                    _save_source_file(
                        db, day, "hourly", hour, "empty", url,
                        payload, http_status, 0, "No tick records",
                    )
                else:
                    _save_source_file(
                        db, day, "hourly", hour, "success", url,
                        payload, http_status, len(ticks),
                    )
                    _save_ticks(db, day, "hourly", ticks)
                    successful.append(hour)
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            _save_source_file(
                db, day, "hourly", hour, "failed", url, error=message,
            )
            failed.append(hour)

        if delay:
            time.sleep(delay)

    return successful, failed, attempted


def day_coverage(db: sqlite3.Connection, day: date) -> dict[str, Any]:
    day_row = db.execute(
        "SELECT * FROM dukascopy_v11_days WHERE trading_date=?",
        (day.isoformat(),),
    ).fetchone()
    sources = db.execute(
        """
        SELECT layout,hour_utc,status,http_status,sha256,compressed_bytes,
               record_count,error,attempts
        FROM dukascopy_v11_source_files
        WHERE trading_date=?
        ORDER BY layout,hour_utc
        """,
        (day.isoformat(),),
    ).fetchall()

    source_rows = [dict(row) for row in sources]
    hourly_success = [
        int(row["hour_utc"]) for row in source_rows
        if row["layout"] == "hourly" and row["status"] == "success"
    ]
    hourly_failed = [
        int(row["hour_utc"]) for row in source_rows
        if row["layout"] == "hourly" and row["status"] == "failed"
    ]
    hourly_empty = [
        int(row["hour_utc"]) for row in source_rows
        if row["layout"] == "hourly" and row["status"] == "empty"
    ]
    hourly_not_found = [
        int(row["hour_utc"]) for row in source_rows
        if row["layout"] == "hourly" and row["status"] == "not_found"
    ]

    return {
        "date_utc": day.isoformat(),
        "status": day_row["status"] if day_row else "not_attempted",
        "source_layout": day_row["source_layout"] if day_row else None,
        "tick_count": _total_day_ticks(db, day),
        "successful_legacy_hours": hourly_success,
        "failed_legacy_hours": hourly_failed,
        "empty_legacy_hours": hourly_empty,
        "not_found_legacy_hours": hourly_not_found,
        "source_files": source_rows,
        "decoder_version": DECODER_VERSION,
        "backtest_eligible": False,
        "eligibility_reason": (
            "Downloader validation is not a complete historical-quality "
            "or strategy-validation approval."
        ),
    }


def download_day(
    db: sqlite3.Connection,
    day: date,
    fetch_hour: Callable[
        [date, int], tuple[list[dict[str, Any]], str]
    ] | None = None,
    request_delay_seconds: float = 0.15,
    fetch_payload: FetchPayload | None = None,
) -> dict[str, Any]:
    """Download one date daily-first, falling back only after daily HTTP 404."""
    if request_delay_seconds < 0:
        raise ValueError("request_delay_seconds cannot be negative")

    cached_day = db.execute(
        "SELECT status FROM dukascopy_v11_days WHERE trading_date=?",
        (day.isoformat(),),
    ).fetchone()

    if cached_day and cached_day["status"] == "success_daily":
        return day_coverage(db, day) | {
            "attempted_this_run": False,
            "fallback_used": False,
        }

    if fetch_hour is not None:
        # Compatibility adapter for the old test interface.
        ticks: list[dict[str, Any]] = []
        for hour in range(24):
            try:
                hour_ticks, status = fetch_hour(day, hour)
                if status == "success":
                    ticks.extend(hour_ticks)
            except Exception:
                pass
        _save_ticks(db, day, "hourly", ticks)
        _set_day_status(
            db, day, "legacy_test_adapter", "hourly",
            _total_day_ticks(db, day),
        )
        return day_coverage(db, day) | {
            "attempted_this_run": True,
            "fallback_used": True,
        }

    fetcher = fetch_payload or _download_payload

    # Reuse a confirmed daily 404. Failed requests remain retryable.
    daily_cached = db.execute(
        """
        SELECT status,error FROM dukascopy_v11_source_files
        WHERE trading_date=? AND layout='daily' AND hour_utc=-1
        """,
        (day.isoformat(),),
    ).fetchone()

    if daily_cached and daily_cached["status"] == "success":
        count = _total_day_ticks(db, day)
        _set_day_status(db, day, "success_daily", "daily", count)
        return day_coverage(db, day) | {
            "attempted_this_run": False,
            "fallback_used": False,
        }

    if daily_cached and daily_cached["status"] == "not_found":
        daily_status = "not_found"
        daily_error = daily_cached["error"] or "Cached HTTP 404"
        daily_attempted = False
    else:
        daily_status, _, daily_error = _download_daily(db, day, fetcher)
        daily_attempted = True

    if daily_status == "success":
        count = _total_day_ticks(db, day)
        _set_day_status(db, day, "success_daily", "daily", count)
        return day_coverage(db, day) | {
            "attempted_this_run": True,
            "fallback_used": False,
        }

    if daily_status == "not_found":
        successful, failed, attempted = _download_legacy_hours(
            db, day, fetcher, request_delay_seconds
        )
        total_ticks = _total_day_ticks(db, day)

        if failed and successful:
            final_status = "legacy_hourly_partial"
        elif failed:
            final_status = "legacy_hourly_failed"
        elif successful:
            final_status = "legacy_hourly_partial"
        else:
            final_status = "legacy_hourly_unavailable"

        _set_day_status(
            db,
            day,
            final_status,
            "hourly",
            total_ticks,
            (
                "Daily endpoint returned 404; "
                f"successful legacy hours={successful}; failed={failed}"
            ),
        )

        result = day_coverage(db, day)
        result.update(
            {
                "attempted_this_run": daily_attempted or bool(attempted),
                "fallback_used": True,
                "legacy_successful_hour_count": len(successful),
                "legacy_failed_hours_this_run": failed,
                "legacy_attempted_hours_this_run": attempted,
            }
        )
        return result

    status_map = {
        "failed": "daily_request_failed",
        "empty": "daily_empty_unverified",
        "invalid": "daily_invalid",
    }
    final_status = status_map.get(daily_status, "daily_unverified")
    _set_day_status(
        db, day, final_status, "daily", _total_day_ticks(db, day), daily_error
    )
    return day_coverage(db, day) | {
        "attempted_this_run": daily_attempted,
        "fallback_used": False,
    }


def export_report(
    db: sqlite3.Connection,
    days: list[date],
    path: Path,
) -> dict[str, Any]:
    day_rows = [day_coverage(db, day) for day in days]
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "pipeline_version": PIPELINE_VERSION,
        "decoder_version": DECODER_VERSION,
        "paper_trading_only": True,
        "live_orders_enabled": False,
        "backtest_eligible": False,
        "summary": {
            "requested_day_count": len(days),
            "daily_success_count": sum(
                row["status"] == "success_daily" for row in day_rows
            ),
            "legacy_partial_day_count": sum(
                row["status"] == "legacy_hourly_partial" for row in day_rows
            ),
            "failed_day_count": sum(
                row["status"] in {
                    "daily_request_failed",
                    "daily_invalid",
                    "legacy_hourly_failed",
                }
                for row in day_rows
            ),
            "total_ticks": sum(row["tick_count"] for row in day_rows),
            "backtest_eligible_day_count": 0,
        },
        "days": day_rows,
    }

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return report

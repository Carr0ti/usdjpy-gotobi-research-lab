
"""Resumable Dukascopy downloader with SQLite checkpoints.

The hourly BI5 decoder currently used by smoke.py is provisional. These
records are research-only and are not backtest eligible until verified.
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

from gotobi_lab.market_data.smoke import fetch_dukascopy_hour

DECODER_VERSION = "dukascopy-hourly-bi5-provisional-v1"


def connect_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS dukascopy_hour_status (
      trading_date TEXT NOT NULL, hour_utc INTEGER NOT NULL CHECK(hour_utc BETWEEN 0 AND 23),
      status TEXT NOT NULL, tick_count INTEGER NOT NULL DEFAULT 0,
      attempts INTEGER NOT NULL DEFAULT 0, last_attempt_utc TEXT NOT NULL,
      error TEXT, decoder_version TEXT NOT NULL,
      PRIMARY KEY(trading_date, hour_utc)
    );
    CREATE TABLE IF NOT EXISTS dukascopy_ticks (
      trading_date TEXT NOT NULL, hour_utc INTEGER NOT NULL, timestamp_ms INTEGER NOT NULL,
      bid REAL NOT NULL, ask REAL NOT NULL, bid_volume REAL NOT NULL, ask_volume REAL NOT NULL,
      decoder_version TEXT NOT NULL,
      PRIMARY KEY(trading_date, hour_utc, timestamp_ms, bid, ask),
      FOREIGN KEY(trading_date, hour_utc)
        REFERENCES dukascopy_hour_status(trading_date, hour_utc) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_dukascopy_ticks_timestamp
      ON dukascopy_ticks(timestamp_ms);
    """)
    db.commit()
    return db


def hour_status(db: sqlite3.Connection, day: date, hour: int) -> str | None:
    row = db.execute(
        "SELECT status FROM dukascopy_hour_status WHERE trading_date=? AND hour_utc=?",
        (day.isoformat(), hour),
    ).fetchone()
    return str(row["status"]) if row else None


def save_hour_result(
    db: sqlite3.Connection, day: date, hour: int, status: str,
    ticks: list[dict[str, Any]], error: str | None = None,
) -> None:
    allowed = {"success", "empty_unverified", "not_found_unverified", "failed"}
    if status not in allowed:
        raise ValueError(f"Unsupported status: {status}")
    if (status == "success") != bool(ticks):
        raise ValueError("Only successful hours must contain ticks")
    day_text = day.isoformat()
    with db:
        old = db.execute(
            "SELECT attempts FROM dukascopy_hour_status WHERE trading_date=? AND hour_utc=?",
            (day_text, hour),
        ).fetchone()
        attempts = (int(old["attempts"]) if old else 0) + 1
        db.execute(
            "DELETE FROM dukascopy_ticks WHERE trading_date=? AND hour_utc=?",
            (day_text, hour),
        )
        db.execute("""
          INSERT INTO dukascopy_hour_status
          (trading_date,hour_utc,status,tick_count,attempts,last_attempt_utc,error,decoder_version)
          VALUES(?,?,?,?,?,?,?,?)
          ON CONFLICT(trading_date,hour_utc) DO UPDATE SET
            status=excluded.status,tick_count=excluded.tick_count,
            attempts=excluded.attempts,last_attempt_utc=excluded.last_attempt_utc,
            error=excluded.error,decoder_version=excluded.decoder_version
        """, (
            day_text, hour, status, len(ticks), attempts,
            datetime.now(timezone.utc).isoformat(), error, DECODER_VERSION,
        ))
        if ticks:
            db.executemany("""
              INSERT OR IGNORE INTO dukascopy_ticks
              (trading_date,hour_utc,timestamp_ms,bid,ask,bid_volume,ask_volume,decoder_version)
              VALUES(?,?,?,?,?,?,?,?)
            """, [
                (day_text, hour, int(t["timestamp_ms"]), float(t["bid"]), float(t["ask"]),
                 float(t.get("bid_volume", 0)), float(t.get("ask_volume", 0)), DECODER_VERSION)
                for t in ticks
            ])


def day_coverage(db: sqlite3.Connection, day: date) -> dict[str, Any]:
    rows = db.execute(
        "SELECT * FROM dukascopy_hour_status WHERE trading_date=? ORDER BY hour_utc",
        (day.isoformat(),),
    ).fetchall()
    by_hour = {int(r["hour_utc"]): r for r in rows}
    successful = [h for h, r in by_hour.items() if r["status"] == "success"]
    unverified = [h for h, r in by_hour.items()
                  if r["status"] in {"empty_unverified", "not_found_unverified"}]
    failed = [h for h, r in by_hour.items() if r["status"] == "failed"]
    unattempted = [h for h in range(24) if h not in by_hour]
    complete = len(successful) == 24 and not unverified and not failed and not unattempted
    ticks = db.execute(
        "SELECT COUNT(*) AS n FROM dukascopy_ticks WHERE trading_date=?",
        (day.isoformat(),),
    ).fetchone()["n"]
    return {
        "date_utc": day.isoformat(),
        "status": "complete_data_coverage" if complete else "incomplete_data_coverage",
        "backtest_eligible": False,
        "decoder_status": "provisional_unverified",
        "decoder_version": DECODER_VERSION,
        "successful_hours": successful,
        "unverified_hours": unverified,
        "failed_hours": failed,
        "unattempted_hours": unattempted,
        "successful_hour_count": len(successful),
        "tick_count": int(ticks),
        "hour_details": [
            {"hour_utc": int(r["hour_utc"]), "status": r["status"],
             "tick_count": int(r["tick_count"]), "attempts": int(r["attempts"]),
             "error": r["error"]}
            for r in rows
        ],
    }


def download_day(
    db: sqlite3.Connection, day: date,
    fetch_hour: Callable[[date, int], tuple[list[dict[str, Any]], str]] | None = None,
    request_delay_seconds: float = 0.15,
) -> dict[str, Any]:
    if request_delay_seconds < 0:
        raise ValueError("request_delay_seconds cannot be negative")
    fetcher = fetch_hour or fetch_dukascopy_hour
    attempted, skipped = [], []
    for hour in range(24):
        if hour_status(db, day, hour) == "success":
            skipped.append(hour)
            continue
        attempted.append(hour)
        try:
            ticks, provider_status = fetcher(day, hour)
            if provider_status == "success" and ticks:
                status, error = "success", None
            elif provider_status == "not_found":
                status, error, ticks = "not_found_unverified", "HTTP 404; closure not verified", []
            elif provider_status == "empty":
                status, error, ticks = "empty_unverified", "Empty/no-tick response", []
            else:
                status, error, ticks = "failed", f"Unexpected provider status: {provider_status}", []
        except Exception as exc:
            status, error, ticks = "failed", str(exc), []
        save_hour_result(db, day, hour, status, ticks, error)
        if request_delay_seconds:
            time.sleep(request_delay_seconds)
    return day_coverage(db, day) | {
        "attempted_hours_this_run": attempted,
        "skipped_successful_hours": skipped,
    }


def export_report(db: sqlite3.Connection, days: list[date], path: Path) -> dict[str, Any]:
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "paper_trading_only": True,
        "live_orders_enabled": False,
        "decoder_status": "provisional_unverified",
        "days": [day_coverage(db, day) for day in days],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report

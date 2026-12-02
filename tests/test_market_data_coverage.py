"""Tests for read-only historical coverage and integrity auditing."""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import date
from pathlib import Path

from gotobi_lab.market_data.coverage import audit_coverage


def _new_db(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.executescript("""
      CREATE TABLE dukascopy_v11_days (
        trading_date TEXT PRIMARY KEY, status TEXT NOT NULL, source_layout TEXT,
        tick_count INTEGER NOT NULL DEFAULT 0, last_attempt_utc TEXT NOT NULL,
        decoder_version TEXT NOT NULL, error TEXT
      );
      CREATE TABLE dukascopy_v11_source_files (
        trading_date TEXT NOT NULL, layout TEXT NOT NULL, hour_utc INTEGER NOT NULL,
        status TEXT NOT NULL, http_status INTEGER, source_url TEXT NOT NULL,
        sha256 TEXT, compressed_bytes INTEGER NOT NULL, record_count INTEGER NOT NULL,
        raw_bi5 BLOB, error TEXT, last_attempt_utc TEXT NOT NULL, attempts INTEGER NOT NULL,
        PRIMARY KEY(trading_date,layout,hour_utc)
      );
      CREATE TABLE dukascopy_v11_ticks (
        trading_date TEXT NOT NULL, timestamp_ms INTEGER NOT NULL, hour_utc INTEGER NOT NULL,
        bid REAL NOT NULL, ask REAL NOT NULL, bid_volume REAL NOT NULL,
        ask_volume REAL NOT NULL, source_layout TEXT NOT NULL, decoder_version TEXT NOT NULL
      );
    """)
    db.commit()
    return db


def _add_success_day(db, day: str, payload: bytes, ticks: int = 1) -> None:
    digest = hashlib.sha256(payload).hexdigest()
    db.execute(
        """INSERT INTO dukascopy_v11_days
           VALUES(?, 'success_daily', 'daily', ?, '2026-12-02T00:00:00+00:00',
                  'dukascopy-bi5-daily-first-v1', NULL)""",
        (day, ticks),
    )
    db.execute(
        """INSERT INTO dukascopy_v11_source_files
           (trading_date,layout,hour_utc,status,http_status,source_url,sha256,
            compressed_bytes,record_count,raw_bi5,error,last_attempt_utc,attempts)
           VALUES(?, 'daily', -1, 'success', 200, 'https://example.test/day.bi5',
                  ?, ?, ?, ?, NULL, '2026-12-02T00:00:00+00:00', 1)""",
        (day, digest, len(payload), ticks, sqlite3.Binary(payload)),
    )
    for i in range(ticks):
        db.execute(
            """INSERT INTO dukascopy_v11_ticks
               VALUES(?, ?, 0, 159.69, 159.70, 1.0, 1.0, 'daily',
                      'dukascopy-bi5-daily-first-v1')""",
            (day, 1_000 + i),
        )
    db.commit()


def test_audit_counts_success_and_not_attempted_dates(tmp_path: Path):
    db = _new_db(tmp_path / "history.sqlite3")
    try:
        _add_success_day(db, "2026-11-27", b"valid-compressed-file", 2)
        report = audit_coverage(
            db, date(2026, 11, 27), date(2026, 11, 29), tmp_path / "out"
        )
        summary = report["summary"]
        assert summary["calendar_day_count"] == 3
        assert summary["daily_success_day_count"] == 1
        assert summary["not_attempted_day_count"] == 2
        assert summary["total_ticks"] == 2
        assert summary["successful_source_files_hash_verified"] == 1
        assert summary["integrity_issue_count"] == 0
        assert report["dates"][1]["status"] == "not_attempted"
        assert report["backtest_eligible"] is False
        assert (tmp_path / "out" / "coverage_by_date.csv").exists()
    finally:
        db.close()


def test_audit_detects_hash_and_tick_count_mismatch(tmp_path: Path):
    db = _new_db(tmp_path / "history.sqlite3")
    try:
        _add_success_day(db, "2026-11-27", b"valid-compressed-file", 1)
        db.execute(
            "UPDATE dukascopy_v11_source_files SET sha256='wrong' WHERE trading_date='2026-11-27'"
        )
        db.execute(
            "UPDATE dukascopy_v11_days SET tick_count=99 WHERE trading_date='2026-11-27'"
        )
        db.commit()
        report = audit_coverage(
            db, date(2026, 11, 27), date(2026, 11, 27), tmp_path / "out"
        )
        assert report["summary"]["successful_source_files_integrity_failed"] == 1
        assert report["summary"]["integrity_issue_count"] == 2
    finally:
        db.close()


def test_audit_reports_legacy_and_bitget_separately(tmp_path: Path):
    db = _new_db(tmp_path / "history.sqlite3")
    try:
        db.execute("CREATE TABLE dukascopy_hour_status (trading_date TEXT, hour_utc INTEGER)")
        db.execute("INSERT INTO dukascopy_hour_status VALUES('2026-11-27', 0)")
        db.execute("CREATE TABLE dukascopy_ticks (trading_date TEXT)")
        db.execute("INSERT INTO dukascopy_ticks VALUES('2026-11-27')")
        db.commit()
        report = audit_coverage(
            db, date(2026, 11, 27), date(2026, 11, 27), tmp_path / "out"
        )
        assert report["legacy_provisional_dataset"]["status"] == "present_provisional"
        assert report["legacy_provisional_dataset"]["hour_rows"] == 1
        assert report["legacy_provisional_dataset"]["tick_rows"] == 1
        assert report["bitget_dataset"]["status"] == "not_collected_in_this_database"
    finally:
        db.close()

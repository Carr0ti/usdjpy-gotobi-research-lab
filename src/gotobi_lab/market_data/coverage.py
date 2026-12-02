"""Read-only coverage and integrity audit for the historical market database."""
from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PIPELINE_VERSION = "1.2"


def _date_range(start: date, end: date) -> list[date]:
    if end < start:
        raise ValueError("end date must be on or after start date")
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def _table_names(db: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def audit_coverage(
    db: sqlite3.Connection,
    start: date,
    end: date,
    output_dir: Path,
) -> dict[str, Any]:
    """Audit stored Dukascopy coverage without changing the database.

    Dates without rows are reported as not_attempted, not as missing market
    sessions: weekends and FX market closures must not be mistaken for gaps.
    """
    dates = _date_range(start, end)
    output_dir.mkdir(parents=True, exist_ok=True)
    db.row_factory = sqlite3.Row
    tables = _table_names(db)

    day_rows: dict[str, sqlite3.Row] = {}
    source_rows: dict[str, list[sqlite3.Row]] = defaultdict(list)
    tick_counts: Counter[str] = Counter()
    tick_bounds: dict[str, tuple[int | None, int | None]] = {}
    tick_quality: dict[str, dict[str, int]] = {}
    duplicate_timestamps: Counter[str] = Counter()

    if "dukascopy_v11_days" in tables:
        for row in db.execute(
            "SELECT * FROM dukascopy_v11_days WHERE trading_date BETWEEN ? AND ?",
            (start.isoformat(), end.isoformat()),
        ):
            day_rows[row["trading_date"]] = row

    if "dukascopy_v11_source_files" in tables:
        for row in db.execute(
            """SELECT trading_date,layout,hour_utc,status,http_status,sha256,
                      compressed_bytes,record_count,raw_bi5,error,attempts
               FROM dukascopy_v11_source_files
               WHERE trading_date BETWEEN ? AND ?
               ORDER BY trading_date,layout,hour_utc""",
            (start.isoformat(), end.isoformat()),
        ):
            source_rows[row["trading_date"]].append(row)

    if "dukascopy_v11_ticks" in tables:
        for row in db.execute(
            """SELECT trading_date,source_layout,COUNT(*) AS n,
                      MIN(timestamp_ms) AS first_ms,MAX(timestamp_ms) AS last_ms,
                      SUM(CASE WHEN bid<=0 OR ask<=0 OR bid>ask THEN 1 ELSE 0 END) AS bad_quotes
               FROM dukascopy_v11_ticks
               WHERE trading_date BETWEEN ? AND ?
               GROUP BY trading_date,source_layout""",
            (start.isoformat(), end.isoformat()),
        ):
            tick_counts[row["trading_date"]] += int(row["n"])
            old = tick_bounds.get(row["trading_date"], (None, None))
            first = row["first_ms"] if old[0] is None else min(old[0], row["first_ms"])
            last = row["last_ms"] if old[1] is None else max(old[1], row["last_ms"])
            tick_bounds[row["trading_date"]] = (first, last)
            quality = tick_quality.setdefault(row["trading_date"], {"bad_quote_count": 0})
            quality["bad_quote_count"] += int(row["bad_quotes"] or 0)
        for row in db.execute(
            """SELECT trading_date, COUNT(*) AS n FROM (
                   SELECT trading_date,timestamp_ms FROM dukascopy_v11_ticks
                   WHERE trading_date BETWEEN ? AND ?
                   GROUP BY trading_date,timestamp_ms HAVING COUNT(*) > 1
               ) GROUP BY trading_date""",
            (start.isoformat(), end.isoformat()),
        ):
            duplicate_timestamps[row["trading_date"]] = int(row["n"])

    # Verify every successful BI5 source file against its stored bytes and
    # independently compare decoded record counts with stored tick rows.
    integrity_issues: list[dict[str, Any]] = []
    integrity_verified = 0
    source_integrity_failed = 0
    for day_text, rows in source_rows.items():
        for row in rows:
            if row["status"] != "success":
                continue
            label = f"{day_text}:{row['layout']}:{row['hour_utc']}"
            payload = row["raw_bi5"]
            issues: list[str] = []
            if payload is None:
                issues.append("successful source has no stored raw BI5 bytes")
            else:
                payload_bytes = bytes(payload)
                actual_hash = hashlib.sha256(payload_bytes).hexdigest()
                if not row["sha256"] or actual_hash != row["sha256"]:
                    issues.append("SHA-256 mismatch")
                if len(payload_bytes) != int(row["compressed_bytes"] or 0):
                    issues.append("compressed byte length mismatch")
            if "dukascopy_v11_ticks" in tables:
                if row["layout"] == "daily":
                    count_row = db.execute(
                        """SELECT COUNT(*) FROM dukascopy_v11_ticks
                           WHERE trading_date=? AND source_layout='daily'""",
                        (day_text,),
                    ).fetchone()
                else:
                    count_row = db.execute(
                        """SELECT COUNT(*) FROM dukascopy_v11_ticks
                           WHERE trading_date=? AND source_layout='hourly' AND hour_utc=?""",
                        (day_text, row["hour_utc"]),
                    ).fetchone()
                if int(count_row[0]) != int(row["record_count"] or 0):
                    issues.append(
                        f"decoded tick count mismatch (source={row['record_count']}, db={count_row[0]})"
                    )
            if issues:
                source_integrity_failed += 1
                integrity_issues.append({"source": label, "issues": "; ".join(issues)})
            else:
                integrity_verified += 1

    daily_tick_counts = Counter()
    legacy_tick_counts = Counter()
    if "dukascopy_v11_ticks" in tables:
        for row in db.execute(
            """SELECT trading_date,source_layout,COUNT(*) AS n
               FROM dukascopy_v11_ticks
               WHERE trading_date BETWEEN ? AND ?
               GROUP BY trading_date,source_layout""",
            (start.isoformat(), end.isoformat()),
        ):
            target = daily_tick_counts if row["source_layout"] == "daily" else legacy_tick_counts
            target[row["trading_date"]] += int(row["n"])

    daily_success_days = 0
    legacy_days = 0
    failed_days = 0
    not_attempted_days = 0
    status_counts: Counter[str] = Counter()
    date_rows: list[dict[str, Any]] = []
    year_stats: dict[str, Counter[str]] = defaultdict(Counter)
    total_ticks = 0
    days_with_ticks = 0
    for day in dates:
        key = day.isoformat()
        day_row = day_rows.get(key)
        status = day_row["status"] if day_row else "not_attempted"
        sources = source_rows.get(key, [])
        count = int(tick_counts[key])
        total_ticks += count
        days_with_ticks += count > 0
        status_counts[status] += 1
        if status == "success_daily":
            daily_success_days += 1
        elif status.startswith("legacy_hourly"):
            legacy_days += 1
        elif status in {"daily_request_failed", "legacy_hourly_failed"}:
            failed_days += 1
        elif status == "not_attempted":
            not_attempted_days += 1

        stored_day_count = int(day_row["tick_count"] or 0) if day_row else 0
        actual_day_count = count
        count_mismatch = bool(day_row and stored_day_count != actual_day_count)
        if duplicate_timestamps[key]:
            integrity_issues.append({
                "source": f"{key}:tick-timestamps",
                "issues": f"{duplicate_timestamps[key]} duplicated UTC timestamps across source layouts",
            })
        if count_mismatch:
            integrity_issues.append({
                "source": f"{key}:day-summary",
                "issues": f"day tick_count mismatch (stored={stored_day_count}, actual={actual_day_count})",
            })

        first_ms, last_ms = tick_bounds.get(key, (None, None))
        daily_sources = sum(r["layout"] == "daily" for r in sources)
        hourly_sources = sum(r["layout"] == "hourly" for r in sources)
        row = {
            "date_utc": key,
            "year": day.year,
            "status": status,
            "source_layout": day_row["source_layout"] if day_row else "",
            "tick_count": count,
            "daily_tick_count": int(daily_tick_counts[key]),
            "legacy_hourly_tick_count": int(legacy_tick_counts[key]),
            "source_file_count": len(sources),
            "daily_source_file_count": daily_sources,
            "legacy_hourly_source_file_count": hourly_sources,
            "first_tick_utc": datetime.fromtimestamp(first_ms / 1000, timezone.utc).isoformat() if first_ms is not None else "",
            "last_tick_utc": datetime.fromtimestamp(last_ms / 1000, timezone.utc).isoformat() if last_ms is not None else "",
            "bad_quote_count": tick_quality.get(key, {}).get("bad_quote_count", 0),
            "duplicate_timestamp_count": duplicate_timestamps[key],
            "day_tick_count_mismatch": count_mismatch,
            "backtest_eligible": False,
        }
        date_rows.append(row)
        year_stats[str(day.year)]["calendar_days"] += 1
        year_stats[str(day.year)][status] += 1
        year_stats[str(day.year)]["ticks"] += count

    year_rows = []
    for year in sorted(year_stats):
        stats = year_stats[year]
        year_rows.append({
            "year": year,
            "calendar_days": stats["calendar_days"],
            "success_daily_days": stats["success_daily"],
            "legacy_hourly_days": sum(v for k, v in stats.items() if k.startswith("legacy_hourly")),
            "failed_days": stats["daily_request_failed"] + stats["legacy_hourly_failed"],
            "not_attempted_days": stats["not_attempted"],
            "total_ticks": stats["ticks"],
        })

    # Older hourly data is intentionally reported separately, not merged into
    # the v1.2 dataset because its decoder/layout validation is provisional.
    old_hourly = {"status": "not_present", "hour_rows": 0, "tick_rows": 0}
    if "dukascopy_hour_status" in tables:
        old_hourly["status"] = "present_provisional"
        old_hourly["hour_rows"] = int(db.execute(
            "SELECT COUNT(*) FROM dukascopy_hour_status WHERE trading_date BETWEEN ? AND ?",
            (start.isoformat(), end.isoformat()),
        ).fetchone()[0])
    if "dukascopy_ticks" in tables:
        old_hourly["tick_rows"] = int(db.execute(
            "SELECT COUNT(*) FROM dukascopy_ticks WHERE trading_date BETWEEN ? AND ?",
            (start.isoformat(), end.isoformat()),
        ).fetchone()[0])

    bitget_tables = sorted(name for name in tables if "bitget" in name.lower())
    bitget_status = "tables_detected" if bitget_tables else "not_collected_in_this_database"

    summary = {
        "start_date_utc": start.isoformat(),
        "end_date_utc": end.isoformat(),
        "calendar_day_count": len(dates),
        "daily_success_day_count": daily_success_days,
        "legacy_hourly_day_count": legacy_days,
        "failed_day_count": failed_days,
        "not_attempted_day_count": not_attempted_days,
        "days_with_ticks": days_with_ticks,
        "total_ticks": total_ticks,
        "successful_source_files_hash_verified": integrity_verified,
        "successful_source_files_integrity_failed": source_integrity_failed,
        "integrity_issue_count": len(integrity_issues),
        "backtest_eligible_day_count": 0,
    }
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "audit_version": "1.0",
        "historical_pipeline_version": PIPELINE_VERSION,
        "paper_trading_only": True,
        "live_orders_enabled": False,
        "backtest_eligible": False,
        "summary": summary,
        "status_counts": dict(sorted(status_counts.items())),
        "legacy_provisional_dataset": old_hourly,
        "bitget_dataset": {"status": bitget_status, "tables": bitget_tables,
                           "note": "Bitget data is audited separately; this audit does not infer missing Bitget history."},
        "important_note": "not_attempted dates are not automatically missing trading sessions; FX weekends and market closures require a separate session calendar.",
        "years": year_rows,
        "dates": date_rows,
        "integrity_issues": integrity_issues,
    }

    (output_dir / "coverage_audit.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    _write_csv(output_dir / "coverage_by_year.csv", year_rows)
    _write_csv(output_dir / "coverage_by_date.csv", date_rows)
    _write_csv(output_dir / "integrity_issues.csv", integrity_issues)
    return report

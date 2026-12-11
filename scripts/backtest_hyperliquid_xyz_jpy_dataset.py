#!/usr/bin/env python3
"""
Initial data-quality-aware Gotobi session backtest.

READ-ONLY:
- No API keys or exchange connections.
- No real orders.
- No fabricated or forward-filled candles.
- Missing bars reject the entire session.
- Results are gross only; costs are not assumed.
"""

from __future__ import annotations

import csv
import json
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
INPUT_DIR = ROOT / "artifacts" / "hyperliquid_xyz_jpy_dataset"
OUTPUT_DIR = ROOT / "artifacts" / "hyperliquid_xyz_jpy_backtest"
TOKYO = ZoneInfo("Asia/Tokyo")

TIMEFRAMES = {
    "1m": ("candles_1m.csv", 60_000),
    "3m": ("candles_3m_derived.csv", 180_000),
    "5m": ("candles_5m_derived.csv", 300_000),
    "15m": ("candles_15m_derived.csv", 900_000),
}

GOTOBI_DAYS = {5, 10, 15, 20, 25, 30}

SESSIONS = (
    {
        "name": "pre_fix_long",
        "direction": "long",
        "entry": time(3, 0),
        "exit": time(9, 55),
    },
    {
        "name": "post_fix_short",
        "direction": "short",
        "entry": time(9, 55),
        "exit": time(10, 20),
    },
)


def utc_iso(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(
        timestamp_ms / 1000, tz=timezone.utc
    ).isoformat()


def tokyo_iso(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(
        timestamp_ms / 1000, tz=timezone.utc
    ).astimezone(TOKYO).isoformat()


def to_epoch_ms(value: datetime) -> int:
    if value.tzinfo is None:
        raise ValueError("Datetime must be timezone-aware.")
    return int(value.timestamp() * 1000)


def ceil_to_interval(timestamp_ms: int, interval_ms: int) -> int:
    return (
        (timestamp_ms + interval_ms - 1) // interval_ms
    ) * interval_ms


def read_candles(path: Path) -> dict[int, dict]:
    if not path.exists():
        raise FileNotFoundError(
            f"Required candle file not found: {path}"
        )

    candles = {}

    with path.open(
        "r", encoding="utf-8-sig", newline=""
    ) as handle:
        reader = csv.DictReader(handle)

        required = {
            "timestamp", "open", "high",
            "low", "close", "volume"
        }

        missing = required.difference(
            reader.fieldnames or []
        )

        if missing:
            raise ValueError(
                f"{path.name} missing columns: {sorted(missing)}"
            )

        for row in reader:
            timestamp = int(float(row["timestamp"]))

            if timestamp in candles:
                raise ValueError(
                    f"Duplicate timestamp {timestamp} in {path.name}"
                )

            candles[timestamp] = {
                "timestamp": timestamp,
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]),
                "source": row.get("source", "unknown"),
            }

    if not candles:
        raise ValueError(f"No candle rows found in {path}")

    return candles


def classify_day(day: date) -> str:
    if day.day in GOTOBI_DAYS:
        if day.weekday() < 5:
            return "gotobi_weekday"
        return "gotobi_weekend"

    if day.weekday() < 5:
        return "ordinary_weekday"

    return "weekend_control"


def make_candidate(
    day: date,
    session: dict,
    interval_ms: int,
    candles: dict[int, dict],
    timeframe: str,
):
    requested_entry = to_epoch_ms(
        datetime.combine(day, session["entry"], TOKYO)
    )

    requested_exit = to_epoch_ms(
        datetime.combine(day, session["exit"], TOKYO)
    )

    entry_ms = ceil_to_interval(
        requested_entry, interval_ms
    )

    exit_ms = ceil_to_interval(
        requested_exit, interval_ms
    )

    base = {
        "date_tokyo": day.isoformat(),
        "day_group": classify_day(day),
        "weekday": day.strftime("%A"),
        "timeframe": timeframe,
        "session": session["name"],
        "direction": session["direction"],
        "requested_entry_tokyo": datetime.combine(
            day, session["entry"], TOKYO
        ).isoformat(),
        "requested_exit_tokyo": datetime.combine(
            day, session["exit"], TOKYO
        ).isoformat(),
        "actual_entry_utc": utc_iso(entry_ms),
        "actual_exit_utc": utc_iso(exit_ms),
        "actual_entry_tokyo": tokyo_iso(entry_ms),
        "actual_exit_tokyo": tokyo_iso(exit_ms),
        "entry_delay_seconds": (
            entry_ms - requested_entry
        ) // 1000,
        "exit_delay_seconds": (
            exit_ms - requested_exit
        ) // 1000,
    }

    if exit_ms <= entry_ms:
        return None, {
            **base,
            "rejection_reason": "invalid_time_window",
        }

    entry = candles.get(entry_ms)
    exit_bar = candles.get(exit_ms)

    if entry is None:
        return None, {
            **base,
            "rejection_reason": "missing_entry_bar",
        }

    if exit_bar is None:
        return None, {
            **base,
            "rejection_reason": "missing_exit_bar",
        }

    expected = list(
        range(entry_ms, exit_ms + interval_ms, interval_ms)
    )

    missing = [
        timestamp
        for timestamp in expected
        if timestamp not in candles
    ]

    if missing:
        return None, {
            **base,
            "rejection_reason": "incomplete_path",
            "missing_bar_count": len(missing),
            "first_missing_utc": utc_iso(missing[0]),
            "last_missing_utc": utc_iso(missing[-1]),
        }

    entry_price = entry["open"]
    exit_price = exit_bar["open"]

    if entry_price <= 0 or exit_price <= 0:
        return None, {
            **base,
            "rejection_reason": "non_positive_price",
        }

    if session["direction"] == "long":
        price_change = exit_price - entry_price
    else:
        price_change = entry_price - exit_price

    gross_bps = (
        price_change / entry_price * 10_000
    )

    sources = Counter(
        candles[timestamp]["source"]
        for timestamp in expected
    )

    trade = {
        **base,
        "entry_price_open": entry_price,
        "exit_price_open": exit_price,
        "directional_price_change": price_change,
        "gross_return_bps": gross_bps,
        "gross_return_pct": gross_bps / 100,
        "bars_in_path_including_exit_bar": len(expected),
        "source_mix": json.dumps(
            dict(sources), sort_keys=True
        ),
        "costs_applied": False,
        "net_return_bps": None,
    }

    return trade, base


def quality_report(
    candles: dict[int, dict],
    interval_ms: int,
) -> dict:
    timestamps = sorted(candles)

    gaps = [
        (right - left) // interval_ms - 1
        for left, right in zip(
            timestamps, timestamps[1:]
        )
        if right - left > interval_ms
    ]

    source_counts = Counter(
        row["source"] for row in candles.values()
    )

    return {
        "rows": len(candles),
        "first_utc": utc_iso(timestamps[0]),
        "last_utc": utc_iso(timestamps[-1]),
        "duplicate_timestamps": 0,
        "gap_count": len(gaps),
        "missing_bars_between_observed_rows": sum(gaps),
        "largest_gap_bars": max(gaps, default=0),
        "source_counts": dict(source_counts),
    }


def summarize(
    trades: list[dict],
    rejected: list[dict],
) -> dict:
    groups = defaultdict(list)
    rejected_counts = Counter()

    for trade in trades:
        key = (
            trade["timeframe"],
            trade["day_group"],
            trade["session"],
        )
        groups[key].append(trade)

    for row in rejected:
        key = (
            row["timeframe"],
            row["day_group"],
            row["session"],
        )
        rejected_counts[key] += 1

    results = []

    all_keys = sorted(
        set(groups) | set(rejected_counts)
    )

    for timeframe, day_group, session in all_keys:
        rows = groups.get(
            (timeframe, day_group, session), []
        )

        returns = [
            row["gross_return_bps"]
            for row in rows
        ]

        results.append({
            "timeframe": timeframe,
            "day_group": day_group,
            "session": session,
            "accepted_trades": len(rows),
            "rejected_sessions": rejected_counts.get(
                (timeframe, day_group, session), 0
            ),
            "win_rate_pct": (
                sum(value > 0 for value in returns)
                / len(returns) * 100
                if returns else None
            ),
            "mean_gross_bps": (
                statistics.mean(returns)
                if returns else None
            ),
            "median_gross_bps": (
                statistics.median(returns)
                if returns else None
            ),
            "total_gross_bps_simple_sum": (
                sum(returns) if returns else None
            ),
        })

    return {
        "summary_by_timeframe_day_group_session": results,
        "accepted_trade_count": len(trades),
        "rejected_session_count": len(rejected),
    }


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    if not rows:
        path.write_text(
            "no_rows\n", encoding="utf-8"
        )
        return

    fields = list(dict.fromkeys(
        key for row in rows for key in row.keys()
    ))

    with path.open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(
            handle, fieldnames=fields
        )
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    all_trades = []
    all_rejected = []
    quality = {}

    coverage_start = None
    coverage_end = None

    for timeframe, (filename, interval_ms) in TIMEFRAMES.items():
        path = INPUT_DIR / filename

        print(
            f"Loading {timeframe}: {path}",
            flush=True,
        )

        candles = read_candles(path)
        quality[timeframe] = quality_report(
            candles, interval_ms
        )

        first = min(candles)
        last = max(candles)

        coverage_start = (
            first if coverage_start is None
            else min(coverage_start, first)
        )

        coverage_end = (
            last if coverage_end is None
            else max(coverage_end, last)
        )

        first_day = datetime.fromtimestamp(
            first / 1000, timezone.utc
        ).astimezone(TOKYO).date()

        last_day = datetime.fromtimestamp(
            last / 1000, timezone.utc
        ).astimezone(TOKYO).date()

        current = first_day

        while current <= last_day:
            for session in SESSIONS:
                trade, rejected = make_candidate(
                    current,
                    session,
                    interval_ms,
                    candles,
                    timeframe,
                )

                if trade is not None:
                    all_trades.append(trade)
                else:
                    all_rejected.append(rejected)

            current += timedelta(days=1)

        accepted = sum(
            row["timeframe"] == timeframe
            for row in all_trades
        )

        print(
            f"{timeframe}: {quality[timeframe]['rows']} bars; "
            f"{accepted} accepted sessions so far",
            flush=True,
        )

    summary = summarize(
        all_trades, all_rejected
    )

    report = {
        "project": "USDJPY Gotobi Research Lab",
        "market": "xyz:JPY",
        "venue": "xyz",
        "research_type": (
            "candle_only_fixed_time_session_backtest"
        ),
        "built_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),
        "coverage_start_utc": (
            utc_iso(coverage_start)
            if coverage_start else None
        ),
        "coverage_end_utc": (
            utc_iso(coverage_end)
            if coverage_end else None
        ),
        "timeframes": quality,
        "strategy_windows_jst": [
            {
                "session": "pre_fix_long",
                "direction": "long",
                "requested_entry": "03:00",
                "requested_exit": "09:55",
            },
            {
                "session": "post_fix_short",
                "direction": "short",
                "requested_entry": "09:55",
                "requested_exit": "10:20",
            },
        ],
        "day_groups": {
            "gotobi_weekday": (
                "Original Gotobi dates on weekdays."
            ),
            "gotobi_weekend": (
                "Original Gotobi dates on weekends."
            ),
            "ordinary_weekday": (
                "Non-Gotobi Monday-Friday control sessions."
            ),
            "weekend_control": (
                "Non-Gotobi weekend control sessions."
            ),
        },
        "calendar_adjustments_applied": False,
        "calendar_note": (
            "This first pass tests original calendar Gotobi "
            "dates only. Previous/next Japanese business-day "
            "adjustments are not applied."
        ),
        "execution_assumptions": {
            "entry_price": (
                "Open of first timeframe bar at or after "
                "requested JST entry."
            ),
            "exit_price": (
                "Open of first timeframe bar at or after "
                "requested JST exit."
            ),
            "continuity": (
                "Every expected bar from entry through "
                "the exit bar must exist."
            ),
            "missing_data": (
                "Reject session; never fill, interpolate, "
                "or fabricate candles."
            ),
            "costs": (
                "No fees, spread, funding, or slippage applied. "
                "Gross results only."
            ),
            "bid_ask": (
                "Unavailable in this candle dataset. "
                "OHLC open is not executable bid/ask."
            ),
            "leverage": "Not applied.",
            "orders": "Offline simulation only.",
        },
        "limitations": [
            "15m requested times shift forward to the next 15m boundary.",
            "3m and 5m data use only complete 1m groups.",
            "Sparse data may cause a high session rejection rate.",
            "Results are preliminary, not net profitability.",
        ],
        **summary,
    }

    write_csv(
        OUTPUT_DIR / "trades_all_timeframes.csv",
        all_trades,
    )

    write_csv(
        OUTPUT_DIR / "rejected_sessions_all_timeframes.csv",
        all_rejected,
    )

    (OUTPUT_DIR / "backtest_report.json").write_text(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print(
        "\n========== INITIAL BACKTEST COMPLETE =========="
    )

    print(json.dumps(summary, indent=2))
    print(f"Accepted trades: {len(all_trades)}")
    print(f"Rejected sessions: {len(all_rejected)}")
    print(f"Outputs: {OUTPUT_DIR.resolve()}")


if __name__ == "__main__":
    main()

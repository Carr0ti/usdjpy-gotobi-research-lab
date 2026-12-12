
#!/usr/bin/env python3
"""
Sparse-trade-aware Gotobi fixed-time event study, version 2.

READ-ONLY:
- Reads the existing consolidated 1m CSV.
- No exchange requests or API keys.
- No trading orders.
- No synthetic or forward-filled candles.
- Uses the first observed candle at or after each requested time.
- Tests separate maximum observation delays: 1, 3, 5 and 15 minutes.
- Does not require every intermediate minute to exist.

IMPORTANT:
This is a fixed-time event study, not a stop-loss/target execution
backtest. Candle open prices are observations, not guaranteed fills.
No fees, spread, funding, slippage or leverage are applied.
"""

from __future__ import annotations

import bisect
import csv
import json
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]

INPUT_FILE = (
    ROOT
    / "artifacts"
    / "hyperliquid_xyz_jpy_dataset"
    / "candles_1m.csv"
)

OUTPUT_DIR = (
    ROOT
    / "artifacts"
    / "hyperliquid_xyz_jpy_event_study_v2"
)

TOKYO = ZoneInfo("Asia/Tokyo")

GOTOBI_DAYS = {5, 10, 15, 20, 25, 30}

MAX_DELAY_MINUTES = [1, 3, 5, 15]

MINUTE_MS = 60_000

SESSIONS = [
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
]


def utc_iso(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(
        timestamp_ms / 1000,
        tz=timezone.utc,
    ).isoformat()


def tokyo_iso(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(
        timestamp_ms / 1000,
        tz=timezone.utc,
    ).astimezone(TOKYO).isoformat()


def requested_epoch_ms(day: date, clock: time) -> int:
    value = datetime.combine(day, clock, tzinfo=TOKYO)
    return int(value.timestamp() * 1000)


def classify_day(day: date) -> str:
    if day.day in GOTOBI_DAYS:
        if day.weekday() < 5:
            return "gotobi_weekday"
        return "gotobi_weekend"

    if day.weekday() < 5:
        return "ordinary_weekday"

    return "weekend_control"


def read_candles(path: Path) -> tuple[list[int], dict[int, dict]]:
    if not path.exists():
        raise FileNotFoundError(
            f"Missing input file: {path}"
        )

    candles: dict[int, dict] = {}

    with path.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as handle:
        reader = csv.DictReader(handle)

        required = {
            "timestamp",
            "open",
            "high",
            "low",
            "close",
            "volume",
        }

        missing = required.difference(
            reader.fieldnames or []
        )

        if missing:
            raise ValueError(
                f"Input CSV is missing columns: {sorted(missing)}"
            )

        for row in reader:
            timestamp = int(float(row["timestamp"]))

            if timestamp in candles:
                raise ValueError(
                    f"Duplicate timestamp: {timestamp}"
                )

            price_values = [
                float(row["open"]),
                float(row["high"]),
                float(row["low"]),
                float(row["close"]),
                float(row["volume"]),
            ]

            if any(value != value for value in price_values):
                raise ValueError(
                    f"Invalid NaN value at timestamp {timestamp}"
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
        raise ValueError("The input candle file is empty.")

    timestamps = sorted(candles)

    return timestamps, candles


def find_observation(
    requested_ms: int,
    timestamps: list[int],
    candles: dict[int, dict],
    maximum_delay_ms: int,
):
    """
    Return the first observed candle at or after requested_ms.

    No previous candle is substituted.
    No missing timestamp is generated.
    """

    index = bisect.bisect_left(
        timestamps,
        requested_ms,
    )

    if index >= len(timestamps):
        return None, "no_observation_after_requested_time"

    actual_ms = timestamps[index]
    delay_ms = actual_ms - requested_ms

    if delay_ms > maximum_delay_ms:
        return None, "observation_exceeds_maximum_delay"

    return {
        **candles[actual_ms],
        "delay_ms": delay_ms,
    }, None


def build_candidate(
    day: date,
    session: dict,
    maximum_delay_minutes: int,
    timestamps: list[int],
    candles: dict[int, dict],
):
    maximum_delay_ms = (
        maximum_delay_minutes * MINUTE_MS
    )

    requested_entry = requested_epoch_ms(
        day,
        session["entry"],
    )

    requested_exit = requested_epoch_ms(
        day,
        session["exit"],
    )

    base = {
        "date_tokyo": day.isoformat(),
        "weekday": day.strftime("%A"),
        "day_group": classify_day(day),
        "session": session["name"],
        "direction": session["direction"],
        "max_delay_minutes": maximum_delay_minutes,
        "requested_entry_tokyo": datetime.combine(
            day,
            session["entry"],
            tzinfo=TOKYO,
        ).isoformat(),
        "requested_exit_tokyo": datetime.combine(
            day,
            session["exit"],
            tzinfo=TOKYO,
        ).isoformat(),
        "requested_entry_utc": utc_iso(requested_entry),
        "requested_exit_utc": utc_iso(requested_exit),
    }

    entry, entry_error = find_observation(
        requested_entry,
        timestamps,
        candles,
        maximum_delay_ms,
    )

    if entry_error:
        return None, {
            **base,
            "rejection_reason": f"entry_{entry_error}",
        }

    exit_observation, exit_error = find_observation(
        requested_exit,
        timestamps,
        candles,
        maximum_delay_ms,
    )

    if exit_error:
        return None, {
            **base,
            "rejection_reason": f"exit_{exit_error}",
        }

    entry_ms = entry["timestamp"]
    exit_ms = exit_observation["timestamp"]

    if exit_ms <= entry_ms:
        return None, {
            **base,
            "rejection_reason": "exit_not_after_entry",
        }

    entry_price = entry["open"]
    exit_price = exit_observation["open"]

    if entry_price <= 0 or exit_price <= 0:
        return None, {
            **base,
            "rejection_reason": "non_positive_observation_price",
        }

    if session["direction"] == "long":
        directional_change = exit_price - entry_price
    else:
        directional_change = entry_price - exit_price

    gross_bps = (
        directional_change / entry_price
    ) * 10_000

    trade = {
        **base,

        "actual_entry_utc": utc_iso(entry_ms),
        "actual_exit_utc": utc_iso(exit_ms),

        "actual_entry_tokyo": tokyo_iso(entry_ms),
        "actual_exit_tokyo": tokyo_iso(exit_ms),

        "entry_delay_seconds": (
            entry["delay_ms"] / 1000
        ),
        "exit_delay_seconds": (
            exit_observation["delay_ms"] / 1000
        ),

        "entry_price_open_observation": entry_price,
        "exit_price_open_observation": exit_price,

        "entry_source": entry["source"],
        "exit_source": exit_observation["source"],

        "entry_volume": entry["volume"],
        "exit_volume": exit_observation["volume"],

        "directional_price_change": directional_change,
        "gross_return_bps": gross_bps,
        "gross_return_pct": gross_bps / 100,

        "observation_elapsed_minutes": (
            (exit_ms - entry_ms) / MINUTE_MS
        ),

        "costs_applied": False,
        "net_return_bps": None,
        "execution_fill_claimed": False,
    }

    return trade, None


def summarize(
    trades: list[dict],
    rejected: list[dict],
) -> dict:
    grouped_trades = defaultdict(list)
    grouped_rejections = Counter()

    for trade in trades:
        key = (
            trade["max_delay_minutes"],
            trade["day_group"],
            trade["session"],
        )
        grouped_trades[key].append(trade)

    for row in rejected:
        key = (
            row["max_delay_minutes"],
            row["day_group"],
            row["session"],
        )
        grouped_rejections[key] += 1

    all_keys = sorted(
        set(grouped_trades) | set(grouped_rejections)
    )

    results = []

    for threshold, day_group, session in all_keys:
        rows = grouped_trades.get(
            (threshold, day_group, session),
            [],
        )

        returns = [
            row["gross_return_bps"]
            for row in rows
        ]

        unique_dates = sorted({
            row["date_tokyo"]
            for row in rows
        })

        results.append({
            "max_delay_minutes": threshold,
            "day_group": day_group,
            "session": session,

            "accepted_sessions": len(rows),
            "rejected_sessions": grouped_rejections.get(
                (threshold, day_group, session),
                0,
            ),

            "unique_accepted_dates": len(unique_dates),

            "win_count": sum(
                value > 0 for value in returns
            ),

            "loss_count": sum(
                value < 0 for value in returns
            ),

            "flat_count": sum(
                value == 0 for value in returns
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
                sum(returns)
                if returns else None
            ),

            "mean_entry_delay_seconds": (
                statistics.mean(
                    row["entry_delay_seconds"]
                    for row in rows
                )
                if rows else None
            ),

            "mean_exit_delay_seconds": (
                statistics.mean(
                    row["exit_delay_seconds"]
                    for row in rows
                )
                if rows else None
            ),

            "accepted_dates": unique_dates,
        })

    rejection_summary = defaultdict(Counter)

    for row in rejected:
        key = (
            row["max_delay_minutes"],
            row["day_group"],
            row["session"],
        )

        rejection_summary[key][
            row["rejection_reason"]
        ] += 1

    rejection_results = []

    for key, reasons in sorted(
        rejection_summary.items()
    ):
        threshold, day_group, session = key

        rejection_results.append({
            "max_delay_minutes": threshold,
            "day_group": day_group,
            "session": session,
            "reasons": dict(reasons),
        })

    return {
        "summary_by_threshold_group_session": results,
        "rejection_reasons": rejection_results,
        "accepted_observations_total": len(trades),
        "rejected_candidates_total": len(rejected),
    }


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    if not rows:
        path.write_text(
            "no_rows\n",
            encoding="utf-8",
        )
        return

    fields = list(dict.fromkeys(
        key
        for row in rows
        for key in row.keys()
    ))

    with path.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=fields,
        )
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    print("Loading existing sparse 1m observations...")

    timestamps, candles = read_candles(INPUT_FILE)

    first_day = datetime.fromtimestamp(
        timestamps[0] / 1000,
        timezone.utc,
    ).astimezone(TOKYO).date()

    last_day = datetime.fromtimestamp(
        timestamps[-1] / 1000,
        timezone.utc,
    ).astimezone(TOKYO).date()

    print(f"Observed rows: {len(timestamps)}")
    print(f"First observation: {utc_iso(timestamps[0])}")
    print(f"Last observation: {utc_iso(timestamps[-1])}")
    print(f"Tokyo date coverage: {first_day} to {last_day}")

    all_trades = []
    all_rejected = []

    current_day = first_day

    total_days = (
        last_day - first_day
    ).days + 1

    processed_days = 0

    while current_day <= last_day:
        processed_days += 1

        for session in SESSIONS:
            for threshold in MAX_DELAY_MINUTES:
                trade, rejection = build_candidate(
                    current_day,
                    session,
                    threshold,
                    timestamps,
                    candles,
                )

                if trade is not None:
                    all_trades.append(trade)
                else:
                    all_rejected.append(rejection)

        if processed_days % 10 == 0:
            print(
                f"Processed {processed_days}/{total_days} days...",
                flush=True,
            )

        current_day += timedelta(days=1)

    summary = summarize(
        all_trades,
        all_rejected,
    )

    source_counts = Counter(
        row["source"]
        for row in candles.values()
    )

    report = {
        "project": "USDJPY Gotobi Research Lab",
        "market": "xyz:JPY",
        "venue": "xyz",

        "research_type": (
            "sparse_trade_aware_fixed_time_event_study"
        ),

        "version": 2,

        "built_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),

        "input_file": str(
            INPUT_FILE.relative_to(ROOT)
        ),

        "input_observations": len(timestamps),

        "coverage": {
            "first_observation_utc": utc_iso(
                timestamps[0]
            ),
            "last_observation_utc": utc_iso(
                timestamps[-1]
            ),
            "first_tokyo_date": first_day.isoformat(),
            "last_tokyo_date": last_day.isoformat(),
            "calendar_days_tested": total_days,
        },

        "input_source_counts": dict(source_counts),

        "tested_maximum_observation_delays_minutes": (
            MAX_DELAY_MINUTES
        ),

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
                "Original Gotobi dates falling Monday-Friday."
            ),
            "gotobi_weekend": (
                "Original Gotobi dates falling Saturday-Sunday."
            ),
            "ordinary_weekday": (
                "Non-Gotobi Monday-Friday control dates."
            ),
            "weekend_control": (
                "Non-Gotobi Saturday-Sunday control dates."
            ),
        },

        "calendar_adjustments_applied": False,

        "observation_method": {
            "entry": (
                "First observed 1m candle timestamp at or after "
                "the requested JST entry time."
            ),
            "exit": (
                "First observed 1m candle timestamp at or after "
                "the requested JST exit time."
            ),
            "price": (
                "Open field of the selected observed 1m candle."
            ),
            "staleness": (
                "Both entry and exit must be within the tested "
                "maximum delay threshold."
            ),
            "intermediate_minutes_required": False,
            "previous_candle_substitution": False,
            "synthetic_candles_created": False,
            "forward_filling": False,
        },

        "execution_assumptions": {
            "fees_applied": False,
            "spread_applied": False,
            "funding_applied": False,
            "slippage_applied": False,
            "leverage_applied": False,
            "net_return_calculated": False,
            "orders_sent": False,
            "execution_fill_claimed": False,
        },

        "limitations": [
            "This is a fixed-time event study, not a stop-loss or target simulation.",
            "Observed candle opens are not guaranteed executable prices.",
            "Sparse candles may reflect minutes without recorded trades.",
            "A later observation can change the measured entry or exit.",
            "Results must be compared across all four delay thresholds.",
            "Original Gotobi dates are used; Japanese holiday adjustments are not applied.",
            "No bid/ask, order book, or transaction cost model is included.",
            "The same calendar date is tested at multiple delay thresholds; these are sensitivity tests, not independent samples.",
            "Small sample sizes do not establish profitability.",
        ],

        **summary,
    }

    write_csv(
        OUTPUT_DIR / "trades_by_delay_threshold.csv",
        all_trades,
    )

    write_csv(
        OUTPUT_DIR / "rejected_candidates_by_delay_threshold.csv",
        all_rejected,
    )

    (OUTPUT_DIR / "summary_by_threshold.json").write_text(
        json.dumps(
            summary,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    (OUTPUT_DIR / "event_study_report.json").write_text(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print("\n========== EVENT STUDY V2 COMPLETE ==========")
    print(
        json.dumps(
            summary,
            indent=2,
            ensure_ascii=False,
        )
    )
    print(f"Accepted observations: {len(all_trades)}")
    print(f"Rejected candidates: {len(all_rejected)}")
    print(f"Output directory: {OUTPUT_DIR.resolve()}")


if __name__ == "__main__":
    main()

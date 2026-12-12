
#!/usr/bin/env python3
"""
Hyperliquid XYZ:JPY Gotobi Event Study V3.

READ-ONLY research:
- Reads the existing consolidated sparse 1m candle CSV.
- Makes no exchange requests and sends no orders.
- Does not create, interpolate, or forward-fill candles.
- Tests observation-delay thresholds of 1, 3, 5 and 15 minutes.
- Reports individual dates, session price ranges, outlier sensitivity,
  and matched ordinary-weekday controls.

IMPORTANT:
Candle open/high/low values are observations, not guaranteed executable
prices. This is not a stop-loss/target execution backtest.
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
    ROOT / "artifacts" / "hyperliquid_xyz_jpy_dataset" / "candles_1m.csv"
)
OUTPUT_DIR = (
    ROOT / "artifacts" / "hyperliquid_xyz_jpy_event_study_v3"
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
        timestamp_ms / 1000, tz=timezone.utc
    ).isoformat()


def tokyo_iso(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(
        timestamp_ms / 1000, tz=timezone.utc
    ).astimezone(TOKYO).isoformat()


def requested_epoch_ms(day: date, clock: time) -> int:
    return int(
        datetime.combine(day, clock, tzinfo=TOKYO).timestamp() * 1000
    )


def classify_day(day: date) -> str:
    if day.day in GOTOBI_DAYS:
        return "gotobi_weekday" if day.weekday() < 5 else "gotobi_weekend"
    return "ordinary_weekday" if day.weekday() < 5 else "weekend_control"


def read_candles(path: Path) -> tuple[list[int], dict[int, dict]]:
    if not path.exists():
        raise FileNotFoundError(f"Missing input file: {path}")

    candles: dict[int, dict] = {}

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"timestamp", "open", "high", "low", "close", "volume"}
        missing = required.difference(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Missing CSV columns: {sorted(missing)}")

        for row in reader:
            ts = int(float(row["timestamp"]))
            if ts in candles:
                raise ValueError(f"Duplicate timestamp: {ts}")

            values = {
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]),
            }

            if any(value != value for value in values.values()):
                raise ValueError(f"NaN candle value at timestamp {ts}")
            if values["open"] <= 0 or values["high"] <= 0 or values["low"] <= 0:
                raise ValueError(f"Non-positive price at timestamp {ts}")
            if values["high"] < values["low"]:
                raise ValueError(f"Invalid high/low at timestamp {ts}")

            candles[ts] = {
                "timestamp": ts,
                **values,
                "source": row.get("source", "unknown"),
            }

    if not candles:
        raise ValueError("Input candle file is empty.")

    timestamps = sorted(candles)
    return timestamps, candles


def find_observation(
    requested_ms: int,
    timestamps: list[int],
    candles: dict[int, dict],
    maximum_delay_ms: int,
):
    index = bisect.bisect_left(timestamps, requested_ms)

    if index >= len(timestamps):
        return None, "no_observation_after_requested_time"

    actual_ms = timestamps[index]
    delay_ms = actual_ms - requested_ms

    if delay_ms > maximum_delay_ms:
        return None, "observation_exceeds_maximum_delay"

    return {**candles[actual_ms], "delay_ms": delay_ms}, None


def build_candidate(
    day: date,
    session: dict,
    threshold: int,
    timestamps: list[int],
    candles: dict[int, dict],
):
    maximum_delay_ms = threshold * MINUTE_MS
    requested_entry = requested_epoch_ms(day, session["entry"])
    requested_exit = requested_epoch_ms(day, session["exit"])

    base = {
        "date_tokyo": day.isoformat(),
        "weekday": day.strftime("%A"),
        "weekday_number": day.weekday(),
        "calendar_month": day.month,
        "day_group": classify_day(day),
        "session": session["name"],
        "direction": session["direction"],
        "max_delay_minutes": threshold,
        "requested_entry_tokyo": datetime.combine(
            day, session["entry"], tzinfo=TOKYO
        ).isoformat(),
        "requested_exit_tokyo": datetime.combine(
            day, session["exit"], tzinfo=TOKYO
        ).isoformat(),
        "requested_entry_utc": utc_iso(requested_entry),
        "requested_exit_utc": utc_iso(requested_exit),
    }

    entry, error = find_observation(
        requested_entry, timestamps, candles, maximum_delay_ms
    )
    if error:
        return None, {**base, "rejection_reason": f"entry_{error}"}

    exit_observation, error = find_observation(
        requested_exit, timestamps, candles, maximum_delay_ms
    )
    if error:
        return None, {**base, "rejection_reason": f"exit_{error}"}

    entry_ms = entry["timestamp"]
    exit_ms = exit_observation["timestamp"]

    if exit_ms <= entry_ms:
        return None, {**base, "rejection_reason": "exit_not_after_entry"}

    entry_price = entry["open"]
    exit_price = exit_observation["open"]

    if entry_price <= 0 or exit_price <= 0:
        return None, {**base, "rejection_reason": "non_positive_price"}

    path_start = bisect.bisect_left(timestamps, entry_ms)
    path_end = bisect.bisect_right(timestamps, exit_ms)
    path_rows = [candles[ts] for ts in timestamps[path_start:path_end]]

    if not path_rows:
        return None, {**base, "rejection_reason": "no_observed_path_candles"}

    observed_high = max(row["high"] for row in path_rows)
    observed_low = min(row["low"] for row in path_rows)

    if session["direction"] == "long":
        gross_bps = (exit_price - entry_price) / entry_price * 10_000
        observed_favorable_bps = (
            (observed_high - entry_price) / entry_price * 10_000
        )
        observed_adverse_bps = (
            (observed_low - entry_price) / entry_price * 10_000
        )
    else:
        gross_bps = (entry_price - exit_price) / entry_price * 10_000
        observed_favorable_bps = (
            (entry_price - observed_low) / entry_price * 10_000
        )
        observed_adverse_bps = (
            (entry_price - observed_high) / entry_price * 10_000
        )

    trade = {
        **base,
        "actual_entry_utc": utc_iso(entry_ms),
        "actual_exit_utc": utc_iso(exit_ms),
        "actual_entry_tokyo": tokyo_iso(entry_ms),
        "actual_exit_tokyo": tokyo_iso(exit_ms),
        "entry_delay_seconds": entry["delay_ms"] / 1000,
        "exit_delay_seconds": exit_observation["delay_ms"] / 1000,
        "entry_price_open_observation": entry_price,
        "exit_price_open_observation": exit_price,
        "entry_source": entry["source"],
        "exit_source": exit_observation["source"],
        "entry_volume": entry["volume"],
        "exit_volume": exit_observation["volume"],
        "observed_path_candle_count": len(path_rows),
        "observed_path_high": observed_high,
        "observed_path_low": observed_low,
        "observed_path_range_bps": (
            (observed_high - observed_low) / entry_price * 10_000
        ),
        "observed_favorable_excursion_bps": observed_favorable_bps,
        "observed_adverse_excursion_bps": observed_adverse_bps,
        "directional_price_change": (
            exit_price - entry_price
            if session["direction"] == "long"
            else entry_price - exit_price
        ),
        "gross_return_bps": gross_bps,
        "gross_return_pct": gross_bps / 100,
        "observation_elapsed_minutes": (exit_ms - entry_ms) / MINUTE_MS,
        "costs_applied": False,
        "net_return_bps": None,
        "execution_fill_claimed": False,
    }

    return trade, None


def safe_mean(values: list[float]):
    return statistics.mean(values) if values else None


def safe_median(values: list[float]):
    return statistics.median(values) if values else None


def summarize_groups(trades: list[dict], rejected: list[dict]) -> dict:
    groups = defaultdict(list)
    rejection_counts = Counter()

    for row in trades:
        groups[
            (row["max_delay_minutes"], row["day_group"], row["session"])
        ].append(row)

    for row in rejected:
        rejection_counts[
            (row["max_delay_minutes"], row["day_group"], row["session"])
        ] += 1

    keys = sorted(set(groups) | set(rejection_counts))
    results = []

    for threshold, day_group, session in keys:
        rows = groups.get((threshold, day_group, session), [])
        returns = [row["gross_return_bps"] for row in rows]

        results.append({
            "max_delay_minutes": threshold,
            "day_group": day_group,
            "session": session,
            "accepted_sessions": len(rows),
            "rejected_sessions": rejection_counts[
                (threshold, day_group, session)
            ],
            "unique_accepted_dates": len({row["date_tokyo"] for row in rows}),
            "win_count": sum(value > 0 for value in returns),
            "loss_count": sum(value < 0 for value in returns),
            "win_rate_pct": (
                sum(value > 0 for value in returns) / len(returns) * 100
                if returns else None
            ),
            "mean_gross_bps": safe_mean(returns),
            "median_gross_bps": safe_median(returns),
            "mean_observed_range_bps": safe_mean([
                row["observed_path_range_bps"] for row in rows
            ]),
            "mean_favorable_excursion_bps": safe_mean([
                row["observed_favorable_excursion_bps"] for row in rows
            ]),
            "mean_adverse_excursion_bps": safe_mean([
                row["observed_adverse_excursion_bps"] for row in rows
            ]),
            "mean_entry_delay_seconds": safe_mean([
                row["entry_delay_seconds"] for row in rows
            ]),
            "mean_exit_delay_seconds": safe_mean([
                row["exit_delay_seconds"] for row in rows
            ]),
            "accepted_dates": sorted({row["date_tokyo"] for row in rows}),
        })

    reason_groups = defaultdict(Counter)
    for row in rejected:
        key = (row["max_delay_minutes"], row["day_group"], row["session"])
        reason_groups[key][row["rejection_reason"]] += 1

    reasons = [
        {
            "max_delay_minutes": key[0],
            "day_group": key[1],
            "session": key[2],
            "reasons": dict(counts),
        }
        for key, counts in sorted(reason_groups.items())
    ]

    return {
        "summary_by_threshold_group_session": results,
        "rejection_reasons": reasons,
        "accepted_observations_total": len(trades),
        "rejected_candidates_total": len(rejected),
    }


def build_outlier_sensitivity(trades: list[dict]) -> list[dict]:
    groups = defaultdict(list)

    for row in trades:
        if row["day_group"] == "gotobi_weekday":
            key = (row["max_delay_minutes"], row["session"])
            groups[key].append(row)

    output = []

    for (threshold, session), rows in sorted(groups.items()):
        ordered = sorted(
            rows,
            key=lambda item: item["gross_return_bps"],
            reverse=True,
        )
        values = [row["gross_return_bps"] for row in ordered]

        for remove_n in range(0, min(3, len(values)) + 1):
            remaining = values[remove_n:]
            output.append({
                "max_delay_minutes": threshold,
                "session": session,
                "best_dates_removed": remove_n,
                "removed_dates": ";".join(
                    row["date_tokyo"] for row in ordered[:remove_n]
                ),
                "remaining_sample_size": len(remaining),
                "remaining_mean_gross_bps": safe_mean(remaining),
                "remaining_median_gross_bps": safe_median(remaining),
                "remaining_win_rate_pct": (
                    sum(value > 0 for value in remaining) / len(remaining) * 100
                    if remaining else None
                ),
            })

    return output


def build_date_contributions(trades: list[dict]) -> list[dict]:
    groups = defaultdict(list)

    for row in trades:
        if row["day_group"] == "gotobi_weekday":
            groups[(row["max_delay_minutes"], row["session"])].append(row)

    output = []

    for (threshold, session), rows in sorted(groups.items()):
        total_positive = sum(
            max(row["gross_return_bps"], 0) for row in rows
        )
        total_negative_abs = sum(
            abs(min(row["gross_return_bps"], 0)) for row in rows
        )

        for row in sorted(rows, key=lambda item: item["date_tokyo"]):
            value = row["gross_return_bps"]
            output.append({
                "date_tokyo": row["date_tokyo"],
                "weekday": row["weekday"],
                "max_delay_minutes": threshold,
                "session": session,
                "gross_return_bps": value,
                "share_of_positive_gross_bps_pct": (
                    max(value, 0) / total_positive * 100
                    if total_positive > 0 else None
                ),
                "share_of_absolute_negative_gross_bps_pct": (
                    abs(min(value, 0)) / total_negative_abs * 100
                    if total_negative_abs > 0 else None
                ),
            })

    return output


def add_matched_controls(trades: list[dict]) -> list[dict]:
    """
    Match each Gotobi weekday to ordinary weekdays in the same calendar
    month and same weekday. If none exist, fall back to same weekday
    across the full available sample. This is descriptive, not causal.
    """
    controls = defaultdict(list)

    for row in trades:
        if row["day_group"] == "ordinary_weekday":
            controls[
                (
                    row["max_delay_minutes"],
                    row["session"],
                    row["calendar_month"],
                    row["weekday_number"],
                )
            ].append(row)

    controls_by_weekday = defaultdict(list)
    for row in trades:
        if row["day_group"] == "ordinary_weekday":
            controls_by_weekday[
                (
                    row["max_delay_minutes"],
                    row["session"],
                    row["weekday_number"],
                )
            ].append(row)

    output = []

    for gotobi in trades:
        if gotobi["day_group"] != "gotobi_weekday":
            continue

        key = (
            gotobi["max_delay_minutes"],
            gotobi["session"],
            gotobi["calendar_month"],
            gotobi["weekday_number"],
        )
        matched = controls.get(key, [])
        method = "same_month_and_weekday"

        if not matched:
            fallback_key = (
                gotobi["max_delay_minutes"],
                gotobi["session"],
                gotobi["weekday_number"],
            )
            matched = controls_by_weekday.get(fallback_key, [])
            method = "same_weekday_full_period_fallback"

        control_mean = safe_mean([
            row["gross_return_bps"] for row in matched
        ])

        output.append({
            "gotobi_date_tokyo": gotobi["date_tokyo"],
            "weekday": gotobi["weekday"],
            "calendar_month": gotobi["calendar_month"],
            "max_delay_minutes": gotobi["max_delay_minutes"],
            "session": gotobi["session"],
            "gotobi_gross_return_bps": gotobi["gross_return_bps"],
            "matched_control_method": method if matched else "no_match",
            "matched_control_sample_size": len(matched),
            "matched_control_mean_gross_bps": control_mean,
            "gotobi_minus_matched_control_bps": (
                gotobi["gross_return_bps"] - control_mean
                if control_mean is not None else None
            ),
            "matched_control_dates": ";".join(
                sorted(row["date_tokyo"] for row in matched)
            ),
        })

    return output


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    if not rows:
        path.write_text("no_rows\n", encoding="utf-8")
        return

    fields = list(dict.fromkeys(
        key for row in rows for key in row.keys()
    ))

    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Loading consolidated sparse 1m observations...")
    timestamps, candles = read_candles(INPUT_FILE)

    first_day = datetime.fromtimestamp(
        timestamps[0] / 1000, timezone.utc
    ).astimezone(TOKYO).date()
    last_day = datetime.fromtimestamp(
        timestamps[-1] / 1000, timezone.utc
    ).astimezone(TOKYO).date()

    print(f"Observed rows: {len(timestamps)}")
    print(f"First UTC observation: {utc_iso(timestamps[0])}")
    print(f"Last UTC observation: {utc_iso(timestamps[-1])}")
    print(f"Tokyo date coverage: {first_day} to {last_day}")

    trades = []
    rejected = []
    current_day = first_day
    total_days = (last_day - first_day).days + 1

    while current_day <= last_day:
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
                    trades.append(trade)
                else:
                    rejected.append(rejection)

        current_day += timedelta(days=1)

    summary = summarize_groups(trades, rejected)
    outliers = build_outlier_sensitivity(trades)
    contributions = build_date_contributions(trades)
    matched = add_matched_controls(trades)

    source_counts = Counter(
        row["source"] for row in candles.values()
    )

    report = {
        "project": "USDJPY Gotobi Research Lab",
        "market": "xyz:JPY",
        "venue": "xyz",
        "research_type": "sparse_trade_aware_gotobi_event_study",
        "version": 3,
        "built_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_file": str(INPUT_FILE.relative_to(ROOT)),
        "input_observations": len(timestamps),
        "coverage": {
            "first_observation_utc": utc_iso(timestamps[0]),
            "last_observation_utc": utc_iso(timestamps[-1]),
            "first_tokyo_date": first_day.isoformat(),
            "last_tokyo_date": last_day.isoformat(),
            "calendar_days_tested": total_days,
        },
        "input_source_counts": dict(source_counts),
        "tested_maximum_observation_delays_minutes": MAX_DELAY_MINUTES,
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
        "outlier_analysis": (
            "For each Gotobi weekday group, recalculates the mean after "
            "removing the best 1, 2 and 3 observed dates. This is a "
            "sensitivity diagnostic, not proof of statistical significance."
        ),
        "matched_control_method": (
            "Each Gotobi weekday is compared with ordinary weekdays "
            "sharing the same weekday and calendar month. If no same-month "
            "match exists, same-weekday observations across the full period "
            "are used. The comparison is descriptive, not causal."
        ),
        "price_path_method": (
            "Observed candle highs and lows between actual observed entry "
            "and exit timestamps. These are observed ranges, not guaranteed "
            "fills or a tick-by-tick path."
        ),
        "calendar_adjustments_applied": False,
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
            "This is a fixed-time event study, not a stop-loss/target simulation.",
            "Candle opens are observations, not guaranteed executable prices.",
            "Sparse candles may omit minutes without recorded trades.",
            "No synthetic candles, interpolation or forward filling are used.",
            "Observed high/low excursions do not establish executable fills.",
            "Matched controls are descriptive and do not establish causation.",
            "Small samples do not establish profitability.",
            "Original Gotobi dates are used; Japanese holiday adjustments are not applied.",
            "Costs, bid/ask spread, funding and slippage are not included.",
            "The same dates are tested at multiple delay thresholds; thresholds are sensitivity tests, not independent samples.",
        ],
        **summary,
    }

    write_csv(OUTPUT_DIR / "trades_by_date_and_threshold.csv", trades)
    write_csv(OUTPUT_DIR / "rejected_candidates.csv", rejected)
    write_csv(OUTPUT_DIR / "outlier_sensitivity.csv", outliers)
    write_csv(OUTPUT_DIR / "date_contributions.csv", contributions)
    write_csv(OUTPUT_DIR / "matched_ordinary_weekday_controls.csv", matched)

    (OUTPUT_DIR / "event_study_v3_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print("\n========== EVENT STUDY V3 COMPLETE ==========")
    print(f"Accepted observations: {len(trades)}")
    print(f"Rejected candidates: {len(rejected)}")
    print(f"Outlier sensitivity rows: {len(outliers)}")
    print(f"Matched Gotobi comparisons: {len(matched)}")
    print(f"Output directory: {OUTPUT_DIR.resolve()}")
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()


#!/usr/bin/env python3
"""
Hyperliquid XYZ:JPY full public-data collector.

READ-ONLY:
- No private keys.
- No signing.
- No trading orders.

Candle history is requested in pages because candleSnapshot returns
at most 5,000 candles per request.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

INFO_URL = "https://api.hyperliquid.xyz/info"
WS_URL = "wss://api.hyperliquid.xyz/ws"
DEX = "xyz"
COIN = "xyz:JPY"

INTERVALS = [
    "1m", "3m", "5m", "15m", "30m",
    "1h", "2h", "4h", "8h", "12h",
    "1d", "3d", "1w", "1M",
]

MAX_CANDLES = 5000
MAX_FUNDING_PAGES = 1000
CANDLE_PAGE_SIZE = MAX_CANDLES - 1

INTERVAL_MS = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
    "3d": 259_200_000,
    "1w": 604_800_000,
}


def utc_now_ms() -> int:
    return int(time.time() * 1000)


def iso_time(ms: int | None = None) -> str:
    if ms is None:
        ms = utc_now_ms()
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )


def api_post(payload: dict[str, Any], timeout: int = 30) -> Any:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        INFO_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Carr0ti-USDJPY-Research-Lab/1.0",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            if response.status != 200:
                raise RuntimeError(
                    f"Hyperliquid HTTP status {response.status}"
                )
            return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Hyperliquid HTTP {exc.code}: {detail[:1000]}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Hyperliquid connection error: {exc}"
        ) from exc


def save_endpoint(
    output_dir: Path,
    filename: str,
    payload: dict[str, Any],
) -> Any:
    print(f"Collecting {filename} ...", flush=True)
    result = api_post(payload)
    write_json(output_dir / filename, result)
    return result


def find_market(meta: Any) -> tuple[dict[str, Any] | None, int | None]:
    if not isinstance(meta, dict):
        return None, None

    universe = meta.get("universe", [])
    if not isinstance(universe, list):
        return None, None

    for index, market in enumerate(universe):
        if not isinstance(market, dict):
            continue
        name = str(market.get("name", ""))
        if name in (COIN, "JPY"):
            return market, index

    return None, None


def collect_metadata(output_dir: Path) -> dict[str, Any]:
    dex_list = save_endpoint(
        output_dir,
        "perp_dexs.json",
        {"type": "perpDexs"},
    )

    meta_and_contexts = save_endpoint(
        output_dir,
        "meta_and_asset_contexts.json",
        {"type": "metaAndAssetCtxs", "dex": DEX},
    )

    meta = save_endpoint(
        output_dir,
        "meta.json",
        {"type": "meta", "dex": DEX},
    )

    market, asset_index = find_market(meta)

    if market is None:
        raise RuntimeError(
            f"Could not find {COIN} in {DEX!r} perp metadata. "
            "Inspect meta.json before proceeding."
        )

    contexts = []
    if (
        isinstance(meta_and_contexts, list)
        and len(meta_and_contexts) >= 2
        and isinstance(meta_and_contexts[1], list)
    ):
        contexts = meta_and_contexts[1]

    context = (
        contexts[asset_index]
        if asset_index is not None and asset_index < len(contexts)
        else None
    )

    write_json(
        output_dir / "market_summary.json",
        {
            "requested_coin": COIN,
            "dex": DEX,
            "metadata_market": market,
            "asset_index": asset_index,
            "asset_context": context,
            "collected_at": iso_time(),
            "warning": (
                "A HIP-3 market is venue-specific. Do not assume its price "
                "or methodology is identical to spot USDJPY or another venue."
            ),
        },
    )

    return {
        "dex_list": dex_list,
        "meta": meta,
        "market": market,
        "asset_index": asset_index,
        "context": context,
    }


def candle_filename(interval: str) -> str:
    # Avoid case-insensitive filename collisions between 1m and 1M.
    if interval == "1M":
        return "candles_1month.json"
    return f"candles_{interval}.json"


def month_start_ms(timestamp_ms: int) -> int:
    dt = datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc)
    month = datetime(dt.year, dt.month, 1, tzinfo=timezone.utc)
    return int(month.timestamp() * 1000)


def next_month_ms(timestamp_ms: int) -> int:
    dt = datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc)
    if dt.month == 12:
        nxt = datetime(dt.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        nxt = datetime(dt.year, dt.month + 1, 1, tzinfo=timezone.utc)
    return int(nxt.timestamp() * 1000)


def expected_candle_times(
    interval: str,
    start_ms: int,
    end_ms: int,
) -> list[int]:
    if end_ms < start_ms:
        return []

    if interval == "1M":
        cursor = month_start_ms(start_ms)
        if cursor < start_ms:
            cursor = next_month_ms(cursor)

        values = []
        while cursor <= end_ms:
            values.append(cursor)
            cursor = next_month_ms(cursor)
        return values

    step = INTERVAL_MS[interval]
    first = ((start_ms + step - 1) // step) * step
    last = (end_ms // step) * step

    if first > last:
        return []

    return list(range(first, last + 1, step))


def collect_interval_candles(
    interval: str,
    start_ms: int,
    end_ms: int,
) -> dict[str, Any]:
    expected = expected_candle_times(interval, start_ms, end_ms)
    if not expected:
        return {
            "candles": [],
            "pages": 0,
            "expected_count": 0,
            "missing_timestamps": [],
            "coverage_complete": True,
            "errors": [],
        }

    if interval == "1M":
        # Monthly bars are far below the endpoint cap for supported
        # lookback periods. Use one request to preserve calendar boundaries.
        pages = [(expected[0], expected[-1])]
    else:
        step = INTERVAL_MS[interval]
        pages = []
        index = 0

        while index < len(expected):
            page_last_index = min(
                index + CANDLE_PAGE_SIZE - 1,
                len(expected) - 1,
            )
            pages.append((expected[index], expected[page_last_index]))
            index = page_last_index + 1

    by_timestamp: dict[int, dict[str, Any]] = {}
    errors: list[str] = []

    for page_number, (page_start, page_end) in enumerate(pages, start=1):
        payload = {
            "type": "candleSnapshot",
            "req": {
                "coin": COIN,
                "interval": interval,
                "startTime": page_start,
                "endTime": page_end,
            },
        }

        try:
            batch = api_post(payload)
            if not isinstance(batch, list):
                raise RuntimeError(
                    f"Page {page_number} returned a non-list response."
                )

            if len(batch) >= MAX_CANDLES:
                errors.append(
                    f"Page {page_number} returned {len(batch)} candles; "
                    "the endpoint cap may have truncated this page."
                )

            for candle in batch:
                if not isinstance(candle, dict):
                    continue
                timestamp = candle.get("t")
                if isinstance(timestamp, (int, float)):
                    by_timestamp[int(timestamp)] = candle

            print(
                f"    {interval} page {page_number}/{len(pages)}: "
                f"{len(batch)} returned",
                flush=True,
            )
        except Exception as exc:
            errors.append(f"Page {page_number}: {exc}")

        if page_number < len(pages):
            time.sleep(0.15)

    candles = [
        by_timestamp[key]
        for key in sorted(by_timestamp)
    ]

    returned_times = set(by_timestamp)
    missing = [
        timestamp
        for timestamp in expected
        if timestamp not in returned_times
    ]

    return {
        "candles": candles,
        "pages": len(pages),
        "expected_count": len(expected),
        "missing_timestamps": missing,
        "coverage_complete": not missing and not errors,
        "errors": errors,
    }


def collect_candles(
    output_dir: Path,
    lookback_days: int,
    intervals: list[str],
) -> dict[str, Any]:
    end_ms = utc_now_ms()
    requested_start_ms = end_ms - lookback_days * 24 * 60 * 60 * 1000
    results: dict[str, Any] = {}

    for interval in intervals:
        filename = candle_filename(interval)
        print(f"Collecting {interval} candles with pagination ...", flush=True)

        try:
            collected = collect_interval_candles(
                interval,
                requested_start_ms,
                end_ms,
            )
            candles = collected["candles"]
            write_json(output_dir / filename, candles)

            first_time = candles[0].get("t") if candles else None
            last_time = candles[-1].get("t") if candles else None

            results[interval] = {
                "file": filename,
                "count": len(candles),
                "pages": collected["pages"],
                "expected_count": collected["expected_count"],
                "missing_count": len(collected["missing_timestamps"]),
                "missing_timestamps_sample": (
                    collected["missing_timestamps"][:20]
                ),
                "coverage_complete": collected["coverage_complete"],
                "errors": collected["errors"],
                "requested_start": iso_time(requested_start_ms),
                "requested_end": iso_time(end_ms),
                "first_candle_time": (
                    iso_time(first_time) if first_time is not None else None
                ),
                "last_candle_time": (
                    iso_time(last_time) if last_time is not None else None
                ),
                "hit_5000_limit_on_any_page": any(
                    "endpoint cap may have truncated" in error
                    for error in collected["errors"]
                ),
            }

            print(
                f"  {interval}: {len(candles)} candles from "
                f"{collected['pages']} page(s); "
                f"{len(collected['missing_timestamps'])} expected timestamps "
                "not returned.",
                flush=True,
            )
        except Exception as exc:
            results[interval] = {
                "file": filename,
                "error": str(exc),
                "coverage_complete": False,
            }
            print(
                f"  WARNING {interval}: {exc}",
                file=sys.stderr,
                flush=True,
            )

        time.sleep(0.15)

    return results


def collect_funding(
    output_dir: Path,
    lookback_days: int,
) -> dict[str, Any]:
    print("Collecting funding history ...", flush=True)

    end_ms = utc_now_ms()
    start_ms = end_ms - lookback_days * 24 * 60 * 60 * 1000
    cursor = start_ms
    all_records: list[Any] = []
    pages = 0
    seen: set[str] = set()

    while cursor < end_ms and pages < MAX_FUNDING_PAGES:
        payload = {
            "type": "fundingHistory",
            "coin": COIN,
            "startTime": cursor,
            "endTime": end_ms,
        }

        batch = api_post(payload)
        pages += 1

        if not isinstance(batch, list) or not batch:
            break

        new_records = 0
        max_timestamp = cursor

        for item in batch:
            if not isinstance(item, dict):
                continue
            timestamp = item.get("time")
            key = json.dumps(item, sort_keys=True, default=str)
            if key not in seen:
                seen.add(key)
                all_records.append(item)
                new_records += 1
            if isinstance(timestamp, (int, float)):
                max_timestamp = max(max_timestamp, int(timestamp))

        if max_timestamp <= cursor or new_records == 0:
            break

        cursor = max_timestamp + 1
        time.sleep(0.15)

    all_records.sort(
        key=lambda item: item.get("time", 0)
        if isinstance(item, dict)
        else 0
    )

    write_json(output_dir / "funding_history.json", all_records)

    first_time = all_records[0].get("time") if all_records else None
    last_time = all_records[-1].get("time") if all_records else None

    return {
        "file": "funding_history.json",
        "records": len(all_records),
        "pages": pages,
        "first_record_time": iso_time(first_time) if first_time else None,
        "last_record_time": iso_time(last_time) if last_time else None,
        "requested_start": iso_time(start_ms),
        "requested_end": iso_time(end_ms),
    }


def collect_snapshot_data(
    output_dir: Path,
    public_address: str | None,
) -> dict[str, Any]:
    result: dict[str, Any] = {}

    requests = {
        "l2_book.json": {"type": "l2Book", "coin": COIN},
        "recent_trades.json": {"type": "recentTrades", "coin": COIN},
        "all_mids.json": {"type": "allMids", "dex": DEX},
        "predicted_fundings.json": {"type": "predictedFundings"},
    }

    for filename, payload in requests.items():
        try:
            data = save_endpoint(output_dir, filename, payload)
            result[filename] = {"ok": True}
            if filename == "l2_book.json" and isinstance(data, dict):
                levels = data.get("levels", [])
                result[filename]["bid_levels"] = (
                    len(levels[0]) if len(levels) > 0 else 0
                )
                result[filename]["ask_levels"] = (
                    len(levels[1]) if len(levels) > 1 else 0
                )
            elif isinstance(data, list):
                result[filename]["records"] = len(data)
        except Exception as exc:
            result[filename] = {"error": str(exc)}
            print(
                f"WARNING {filename}: {exc}",
                file=sys.stderr,
                flush=True,
            )

        time.sleep(0.15)

    if public_address:
        address = public_address.strip()
        if not address.startswith("0x") or len(address) != 42:
            result["user_fees.json"] = {
                "error": (
                    "Public address format is invalid; expected "
                    "0x plus 40 hex characters."
                )
            }
        else:
            try:
                save_endpoint(
                    output_dir,
                    "user_fees.json",
                    {"type": "userFees", "user": address},
                )
                result["user_fees.json"] = {
                    "ok": True,
                    "note": (
                        "Account-specific fee response; verify applicability "
                        "to xyz:JPY."
                    ),
                }
            except Exception as exc:
                result["user_fees.json"] = {"error": str(exc)}

    return result


def collect_websocket(
    output_dir: Path,
    capture_seconds: int,
) -> dict[str, Any]:
    if capture_seconds <= 0:
        return {
            "enabled": False,
            "reason": "Capture duration set to zero.",
        }

    try:
        import websocket
    except ImportError:
        return {
            "enabled": False,
            "error": "websocket-client is not installed.",
        }

    print(
        f"Starting WebSocket capture for {capture_seconds} seconds ...",
        flush=True,
    )

    subscriptions = [
        {"type": "trades", "coin": COIN},
        {"type": "l2Book", "coin": COIN},
        {"type": "activeAssetCtx", "coin": COIN},
    ]

    messages: list[Any] = []
    errors: list[str] = []
    start = time.time()

    try:
        ws = websocket.create_connection(WS_URL, timeout=10)
        ws.settimeout(2)

        for subscription in subscriptions:
            ws.send(
                json.dumps(
                    {"method": "subscribe", "subscription": subscription}
                )
            )

        while time.time() - start < capture_seconds:
            try:
                raw = ws.recv()
                if not raw:
                    continue
                try:
                    messages.append(json.loads(raw))
                except json.JSONDecodeError:
                    messages.append({"raw": raw})
            except websocket.WebSocketTimeoutException:
                continue
            except Exception as exc:
                errors.append(str(exc))
                break

        ws.close()
    except Exception as exc:
        errors.append(str(exc))

    write_json(output_dir / "websocket_messages.json", messages)

    trade_messages = 0
    book_messages = 0
    context_messages = 0

    for message in messages:
        if not isinstance(message, dict):
            continue
        channel = message.get("channel")
        if channel == "trades":
            trade_messages += 1
        elif channel == "l2Book":
            book_messages += 1
        elif channel == "activeAssetCtx":
            context_messages += 1

    return {
        "enabled": True,
        "requested_seconds": capture_seconds,
        "actual_seconds": round(time.time() - start, 2),
        "messages": len(messages),
        "trade_messages": trade_messages,
        "book_messages": book_messages,
        "asset_context_messages": context_messages,
        "errors": errors,
        "file": "websocket_messages.json",
        "note": "Forward-only capture; not historical market data.",
    }


def archive_reference_manifest() -> dict[str, Any]:
    return {
        "status": "reference_only_not_downloaded",
        "official_archive": "s3://hyperliquid-archive",
        "historical_l2_book_pattern": (
            "s3://hyperliquid-archive/market_data/[date]/[hour]/l2Book/[coin].lz4"
        ),
        "historical_asset_context_pattern": (
            "s3://hyperliquid-archive/asset_ctxs/[date].csv.lz4"
        ),
        "node_fill_archive": "s3://hl-mainnet-node-data/node_fills_by_block",
        "other_node_fill_archives": [
            "s3://hl-mainnet-node-data/node_fills",
            "s3://hl-mainnet-node-data/node_trades",
        ],
        "notes": [
            "Archive updates are approximately monthly and may be incomplete or delayed.",
            "The documented archive does not provide historical candle files.",
            "Historical order-book snapshots are not the same as a complete order-by-order event feed.",
            "S3 access is requester-pays and can incur data-transfer charges.",
            "This workflow does not download these archives or configure AWS credentials.",
        ],
        "official_documentation": (
            "https://hyperliquid.gitbook.io/hyperliquid-docs/historical-data"
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only Hyperliquid xyz:JPY public-data collector."
    )
    parser.add_argument("--lookback-days", type=int, default=90)
    parser.add_argument("--capture-seconds", type=int, default=300)
    parser.add_argument("--output", default="hyperliquid_xyz_jpy_full")
    parser.add_argument(
        "--public-address",
        default=os.getenv("HYPERLIQUID_PUBLIC_ADDRESS", ""),
        help="Optional public wallet address for userFees. No private key.",
    )
    parser.add_argument(
        "--intervals",
        default=",".join(INTERVALS),
        help="Comma-separated candle intervals.",
    )
    args = parser.parse_args()

    if args.lookback_days < 1 or args.lookback_days > 3650:
        parser.error("--lookback-days must be between 1 and 3650.")
    if args.capture_seconds < 0 or args.capture_seconds > 3600:
        parser.error("--capture-seconds must be between 0 and 3600.")

    intervals = [
        value.strip()
        for value in args.intervals.split(",")
        if value.strip()
    ]
    invalid = sorted(set(intervals) - set(INTERVALS))
    if invalid:
        parser.error(f"Unsupported intervals: {invalid}")

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    started = utc_now_ms()
    print("=" * 65)
    print("HYPERLIQUID XYZ:JPY FULL PUBLIC-DATA COLLECTION")
    print("READ-ONLY — NO ORDERS — NO PRIVATE KEYS")
    print("=" * 65)

    report: dict[str, Any] = {
        "project": "Carr0ti/usdjpy-gotobi-research-lab",
        "coin": COIN,
        "dex": DEX,
        "started_at": iso_time(started),
        "lookback_days_requested": args.lookback_days,
        "requested_intervals": intervals,
        "read_only": True,
    }

    try:
        metadata = collect_metadata(output_dir)
        report["market"] = {
            "name": metadata["market"].get("name"),
            "szDecimals": metadata["market"].get("szDecimals"),
            "maxLeverage": metadata["market"].get("maxLeverage"),
            "onlyIsolated": metadata["market"].get("onlyIsolated"),
            "asset_index": metadata["asset_index"],
        }
    except Exception as exc:
        report["fatal_error"] = (
            f"Market metadata validation failed: {exc}"
        )
        report["finished_at"] = iso_time()
        write_json(output_dir / "collection_report.json", report)
        print(report["fatal_error"], file=sys.stderr)
        return 2

    report["candles"] = collect_candles(
        output_dir,
        args.lookback_days,
        intervals,
    )

    try:
        report["funding"] = collect_funding(
            output_dir,
            args.lookback_days,
        )
    except Exception as exc:
        report["funding"] = {"error": str(exc)}
        print(
            f"WARNING funding history: {exc}",
            file=sys.stderr,
        )

    report["snapshots"] = collect_snapshot_data(
        output_dir,
        args.public_address or None,
    )

    report["websocket"] = collect_websocket(
        output_dir,
        args.capture_seconds,
    )

    report["historical_archive"] = archive_reference_manifest()
    write_json(
        output_dir / "historical_archive_manifest.json",
        report["historical_archive"],
    )

    report["finished_at"] = iso_time()
    report["duration_seconds"] = round(
        (utc_now_ms() - started) / 1000,
        2,
    )

    write_json(output_dir / "collection_report.json", report)

    print("\nCOLLECTION SUMMARY")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"\nFiles saved in: {output_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

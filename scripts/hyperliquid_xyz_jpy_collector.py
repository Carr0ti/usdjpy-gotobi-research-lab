
#!/usr/bin/env python3
"""Read-only public market-data collector for Hyperliquid HIP-3 xyz:JPY."""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

INFO = "https://api.hyperliquid.xyz/info"
WS = "wss://api.hyperliquid.xyz/ws"

DEX = "xyz"
COIN = "xyz:JPY"

# Official base perpetual taker rate before HIP-3 scaling and discounts.
BASE_TAKER = 0.00045


def now_ms():
    return int(time.time() * 1000)


def iso(ms=None):
    timestamp = now_ms() if ms is None else ms
    return datetime.fromtimestamp(
        timestamp / 1000, timezone.utc
    ).isoformat()


def session_flags(ms=None):
    dt = datetime.fromtimestamp(
        (now_ms() if ms is None else ms) / 1000,
        timezone.utc,
    )

    weekday = dt.weekday()
    weekend_day = weekday >= 5

    # Approximate UTC proxy. Actual FX weekly close changes with DST.
    fx_closed_proxy = (
        weekend_day
        or (weekday == 4 and dt.hour >= 21)
        or (weekday == 6 and dt.hour < 22)
    )

    return {
        "utc_weekday": dt.strftime("%A"),
        "utc_weekend_calendar_day": weekend_day,
        "fx_closed_proxy_utc_approx": fx_closed_proxy,
        "note": (
            "Approximate UTC weekend proxy only; actual FX weekly "
            "close shifts with daylight saving."
        ),
    }


def api(payload):
    request = Request(
        INFO,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Carr0ti-Gotobi-Research/1.0",
        },
    )

    try:
        with urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode())

    except HTTPError as error:
        body = error.read().decode(errors="replace")[:800]
        raise RuntimeError(
            f"Info API HTTP {error.code}: {body}"
        ) from error

    except (URLError, TimeoutError) as error:
        raise RuntimeError(
            f"Info API request failed: {error}"
        ) from error


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )


def csv_out(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)

    fields = list(
        dict.fromkeys(
            key
            for row in rows
            for key in row
        )
    )

    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fields,
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)


def find_jpy(universe):
    """
    Find the JPY market in the xyz DEX metadata.

    Hyperliquid metadata may expose the market name as either:
      - JPY
      - xyz:JPY

    A different DEX prefix is rejected to avoid selecting the wrong market.
    """

    for index, market in enumerate(universe):
        name = str(market.get("name", "")).strip().upper()

        if name in ("JPY", "XYZ:JPY"):
            return index, market

    names = [
        market.get("name")
        for market in universe
    ]

    raise RuntimeError(
        "JPY market not found in xyz DEX. "
        f"Expected JPY or xyz:JPY. Markets returned: {names}"
    )


def fee_estimate(dex):
    if (
        not dex
        or dex.get("deployerFeeScale") is None
        or dex.get("growthMode") is None
    ):
        return (
            None,
            "unknown: deployerFeeScale/growthMode unavailable",
        )

    scale = float(dex["deployerFeeScale"])

    hip3_scale = (
        scale + 1
        if scale < 1
        else scale * 2
    )

    growth_scale = (
        0.1
        if bool(dex["growthMode"])
        else 1.0
    )

    rate = BASE_TAKER * hip3_scale * growth_scale

    return (
        rate,
        (
            "Protocol estimate; excludes personal tier, "
            "staking and referral discounts."
        ),
    )


def discover(out, user_address=None):
    meta = api({
        "type": "meta",
        "dex": DEX,
    })

    contexts_response = api({
        "type": "metaAndAssetCtxs",
        "dex": DEX,
    })

    dexes = api({
        "type": "perpDexs",
    })

    if (
        not isinstance(meta, dict)
        or not isinstance(meta.get("universe"), list)
    ):
        raise RuntimeError(
            "Unexpected meta response for xyz DEX."
        )

    index, market = find_jpy(meta["universe"])

    contexts = (
        contexts_response[1]
        if (
            isinstance(contexts_response, list)
            and len(contexts_response) > 1
        )
        else []
    )

    context = (
        contexts[index]
        if index < len(contexts)
        else {}
    )

    dex = None

    if isinstance(dexes, list):
        dex = next(
            (
                item
                for item in dexes
                if (
                    isinstance(item, dict)
                    and str(item.get("name", "")).lower() == DEX
                )
            ),
            None,
        )

    rate, fee_note = fee_estimate(dex)

    user_fees = (
        api({
            "type": "userFees",
            "user": user_address,
        })
        if user_address
        else None
    )

    result = {
        "checked_at": iso(),
        "dex": DEX,

        # Important: use the canonical API coin identifier.
        # Do not prepend xyz to a metadata name that may
        # already contain the xyz: prefix.
        "coin": COIN,

        "market_metadata": market,
        "asset_context": context,
        "dex_metadata": dex,
        "protocol_taker_rate_estimate": rate,
        "fee_note": fee_note,
        "account_fee_response": user_fees,

        "raw": {
            "meta": meta,
            "context": context,
            "perpDexs": dex,
            "userFees": user_fees,
        },
    }

    dump(
        out / "market_verification.json",
        result,
    )

    return result


def candles(out, days, interval):
    end_time = now_ms()
    start_time = end_time - days * 86400000

    data = api({
        "type": "candleSnapshot",
        "req": {
            "coin": COIN,
            "interval": interval,
            "startTime": start_time,
            "endTime": end_time,
        },
    })

    if not isinstance(data, list):
        raise RuntimeError(
            "Unexpected candleSnapshot response."
        )

    data = sorted(
        data,
        key=lambda item: int(item.get("t", 0)),
    )

    rows = [
        {
            "open_time_ms": int(item["t"]),
            "close_time_ms": int(item["T"]),
            "open": item["o"],
            "high": item["h"],
            "low": item["l"],
            "close": item["c"],
            "volume": item.get("v"),
            "trades": item.get("n"),
            "interval": item.get("i", interval),
        }
        for item in data
    ]

    csv_out(
        out / f"candles_{interval}.csv",
        rows,
    )

    dump(
        out / f"candles_{interval}.json",
        rows,
    )

    minutes_per_bar = {
        "1m": 1,
        "3m": 3,
        "5m": 5,
        "15m": 15,
        "30m": 30,
        "1h": 60,
        "2h": 120,
        "4h": 240,
        "8h": 480,
        "12h": 720,
        "1d": 1440,
        "3d": 4320,
        "1w": 10080,
        "1M": 43200,
    }[interval]

    expected_bars = (
        days * 1440 // minutes_per_bar
    )

    first = (
        rows[0]["open_time_ms"]
        if rows
        else None
    )

    last = (
        rows[-1]["open_time_ms"]
        if rows
        else None
    )

    return {
        "requested_days": days,
        "interval": interval,
        "expected_bars": expected_bars,
        "returned_bars": len(rows),
        "endpoint_limit": 5000,
        "coverage_start": iso(first) if first else None,
        "coverage_end": iso(last) if last else None,
        "approx_coverage_days": (
            round((last - first) / 86400000, 3)
            if first and last
            else 0
        ),
        "full_window_confirmed": (
            bool(rows)
            and len(rows) >= expected_bars
        ),
        "note": (
            "The endpoint exposes at most 5,000 recent candles. "
            "90 days at 15m requires 8,640 bars, so that "
            "combination cannot provide the full requested window "
            "from one snapshot response."
        ),
    }


def funding(out, days):
    end_time = now_ms()
    cursor = end_time - days * 86400000

    all_rows = []
    pages = 0

    while cursor < end_time and pages < 30:
        batch = api({
            "type": "fundingHistory",
            "coin": COIN,
            "startTime": cursor,
            "endTime": end_time,
        })

        if not isinstance(batch, list):
            raise RuntimeError(
                "Unexpected fundingHistory response."
            )

        if not batch:
            break

        all_rows.extend(batch)
        pages += 1

        latest = max(
            (
                int(
                    item.get(
                        "time",
                        item.get("timestamp", 0),
                    )
                )
                for item in batch
            ),
            default=0,
        )

        if latest <= cursor:
            break

        cursor = latest + 1

        if len(batch) < 500:
            break

    unique = {
        json.dumps(item, sort_keys=True): item
        for item in all_rows
    }

    rows = sorted(
        unique.values(),
        key=lambda item: int(
            item.get(
                "time",
                item.get("timestamp", 0),
            )
        ),
    )

    normalized = [
        {
            "time_ms": int(
                item.get(
                    "time",
                    item.get("timestamp", 0),
                )
            ),
            "funding_rate": item.get(
                "fundingRate",
                item.get("funding_rate"),
            ),
            "premium": item.get("premium"),
            "raw_json": json.dumps(
                item,
                sort_keys=True,
            ),
        }
        for item in rows
    ]

    csv_out(
        out / "funding_history.csv",
        normalized,
    )

    dump(
        out / "funding_history_raw.json",
        rows,
    )

    return {
        "requested_days": days,
        "rows": len(rows),
        "pages": pages,
        "coverage_start": (
            iso(normalized[0]["time_ms"])
            if normalized and normalized[0]["time_ms"]
            else None
        ),
        "coverage_end": (
            iso(normalized[-1]["time_ms"])
            if normalized and normalized[-1]["time_ms"]
            else None
        ),
        "note": (
            "Funding history is requested in time-range batches. "
            "Actual returned coverage is reported."
        ),
    }


def book_cost(book, notional, side, fee_rate):
    levels = book.get("levels") or [[], []]

    bids = levels[0]
    asks = levels[1]

    if not bids or not asks:
        return {
            "status": "empty_book",
            "notional": notional,
            "side": side,
        }

    bid = float(bids[0]["px"])
    ask = float(asks[0]["px"])
    mid = (bid + ask) / 2

    remaining = notional
    filled = 0.0
    quantity = 0.0

    levels_to_walk = (
        asks
        if side == "buy"
        else bids
    )

    for level in levels_to_walk:
        price = float(level["px"])
        size = float(level["sz"])
        available_notional = price * size

        take = min(
            remaining,
            available_notional,
        )

        if take > 0:
            filled += take
            quantity += take / price
            remaining -= take

        if remaining <= max(
            1e-8,
            notional * 1e-10,
        ):
            break

    complete = remaining <= max(
        1e-8,
        notional * 1e-10,
    )

    average_price = (
        filled / quantity
        if quantity
        else None
    )

    impact = (
        (
            average_price - mid
            if side == "buy"
            else mid - average_price
        )
        / mid
        * 10000
        if average_price
        else None
    )

    return {
        "status": (
            "filled_in_snapshot"
            if complete
            else "insufficient_visible_depth"
        ),
        "notional_usd_assumption": notional,
        "side": side,
        "best_bid": bid,
        "best_ask": ask,
        "mid": mid,
        "spread_bps": (
            (ask - bid) / mid * 10000
        ),
        "average_price": average_price,
        "book_walk_impact_bps": impact,
        "filled_notional": filled,
        "unfilled_notional": max(
            0,
            remaining,
        ),
        "estimated_fee_usd": (
            filled * fee_rate
            if complete and fee_rate is not None
            else None
        ),
        "fee_rate_assumption": fee_rate,
        "warning": (
            "Snapshot simulation only; not a fill guarantee. "
            "No order is submitted."
        ),
    }


async def websocket_capture(out, seconds):
    import websockets

    trades_path = out / "live_trades_ws.jsonl"
    books_path = out / "live_book_context_ws.jsonl"

    trade_count = 0
    other_count = 0
    started = time.monotonic()

    subscriptions = [
        {
            "type": "trades",
            "coin": COIN,
        },
        {
            "type": "l2Book",
            "coin": COIN,
        },
        {
            "type": "activeAssetCtx",
            "coin": COIN,
        },
    ]

    async with websockets.connect(
        WS,
        ping_interval=20,
        ping_timeout=20,
        close_timeout=5,
    ) as websocket:

        for subscription in subscriptions:
            await websocket.send(
                json.dumps({
                    "method": "subscribe",
                    "subscription": subscription,
                })
            )

        with (
            trades_path.open("a", encoding="utf-8") as trades_file,
            books_path.open("a", encoding="utf-8") as books_file,
        ):
            while (
                time.monotonic() - started < seconds
            ):
                try:
                    message = json.loads(
                        await asyncio.wait_for(
                            websocket.recv(),
                            timeout=10,
                        )
                    )

                except asyncio.TimeoutError:
                    continue

                record = {
                    "received_at": iso(),
                    "session": session_flags(),
                    "message": message,
                }

                channel = message.get("channel", "")

                if channel == "trades":
                    trades_file.write(
                        json.dumps(record) + "\n"
                    )
                    trades_file.flush()

                    data = message.get("data")

                    trade_count += (
                        len(data)
                        if isinstance(data, list)
                        else 1
                    )

                elif channel in (
                    "l2Book",
                    "activeAssetCtx",
                ):
                    books_file.write(
                        json.dumps(record) + "\n"
                    )
                    books_file.flush()

                    other_count += 1

    return {
        "seconds": seconds,
        "trade_rows_or_messages": trade_count,
        "book_or_context_messages": other_count,
        "note": (
            "Forward-looking live capture only; "
            "this is not historical trade backfill."
        ),
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--lookback-days",
        type=int,
        default=90,
    )

    parser.add_argument(
        "--interval",
        default="15m",
        choices=[
            "1m", "3m", "5m", "15m", "30m",
            "1h", "2h", "4h", "8h", "12h",
            "1d", "3d", "1w", "1M",
        ],
    )

    parser.add_argument(
        "--capture-seconds",
        type=int,
        default=60,
    )

    parser.add_argument(
        "--output",
        default="data/raw/hyperliquid_xyz_jpy",
    )

    parser.add_argument(
        "--user-address",
        default=None,
        help=(
            "Optional PUBLIC address for read-only userFees lookup; "
            "never a private key."
        ),
    )

    parser.add_argument(
        "--taker-fee-rate",
        type=float,
        default=None,
        help=(
            "Optional decimal override; "
            "0.00009 means 0.009%%."
        ),
    )

    parser.add_argument(
        "--skip-websocket",
        action="store_true",
    )

    args = parser.parse_args()

    if not 1 <= args.lookback_days <= 365:
        parser.error(
            "--lookback-days must be 1..365"
        )

    if not 0 <= args.capture_seconds <= 300:
        parser.error(
            "--capture-seconds must be 0..300"
        )

    if (
        args.taker_fee_rate is not None
        and not 0 <= args.taker_fee_rate <= 0.01
    ):
        parser.error(
            "Invalid fee rate."
        )

    run_id = datetime.now(
        timezone.utc
    ).strftime("%Y%m%dT%H%M%SZ")

    output = (
        Path(args.output) / run_id
    )

    output.mkdir(
        parents=True,
        exist_ok=True,
    )

    report = {
        "project": "USDJPY Gotobi Research Lab",
        "collector": "Hyperliquid HIP-3 xyz:JPY",
        "run_id": run_id,
        "started_at": iso(),
        "safety": {
            "read_only": True,
            "private_keys_used": False,
            "orders_submitted": False,
        },
    }

    errors = []

    try:
        verified = discover(
            output,
            args.user_address,
        )

        metadata = verified["market_metadata"]

        report["market_verification"] = {
            "market_found": True,
            "api_coin": verified["coin"],
            "szDecimals": metadata.get("szDecimals"),
            "maxLeverage": metadata.get("maxLeverage"),
            "onlyIsolated": metadata.get("onlyIsolated"),
            "protocol_taker_rate_estimate": (
                verified["protocol_taker_rate_estimate"]
            ),
            "fee_note": verified["fee_note"],
        }

    except Exception as error:
        report["market_verification"] = {
            "market_found": False,
            "error": str(error),
        }

        report["errors"] = [str(error)]

        dump(
            output / "report.json",
            report,
        )

        print(
            json.dumps(report, indent=2)
        )

        return 2

    fee_rate = (
        args.taker_fee_rate
        if args.taker_fee_rate is not None
        else verified["protocol_taker_rate_estimate"]
    )

    report["fee_rate_used"] = fee_rate

    collection_tasks = [
        (
            "candles",
            lambda: candles(
                output,
                args.lookback_days,
                args.interval,
            ),
        ),
        (
            "funding",
            lambda: funding(
                output,
                args.lookback_days,
            ),
        ),
    ]

    for label, function in collection_tasks:
        try:
            report[label] = function()

        except Exception as error:
            errors.append(
                f"{label}: {error}"
            )

            report[label] = {
                "error": str(error),
            }

    try:
        orderbook = api({
            "type": "l2Book",
            "coin": COIN,
        })

        dump(
            output / "initial_orderbook.json",
            {
                "captured_at": iso(),
                "session": session_flags(),
                "book": orderbook,
            },
        )

        levels = (
            orderbook.get("levels")
            or [[], []]
        )

        report["initial_orderbook"] = {
            "time_ms": orderbook.get("time"),
            "bid_levels": len(levels[0]),
            "ask_levels": len(levels[1]),
        }

        simulations = [
            book_cost(
                orderbook,
                notional,
                side,
                fee_rate,
            )
            for notional in (
                500,
                1000,
                5000,
                10000,
            )
            for side in (
                "buy",
                "sell",
            )
        ]

        report["cost_simulation"] = {
            "fee_rate": fee_rate,
            "simulations": simulations,
        }

        dump(
            output / "cost_simulation.json",
            report["cost_simulation"],
        )

    except Exception as error:
        errors.append(
            f"orderbook/costs: {error}"
        )

        report["cost_simulation"] = {
            "error": str(error),
        }

    if (
        not args.skip_websocket
        and args.capture_seconds
    ):
        try:
            report["live_capture"] = asyncio.run(
                websocket_capture(
                    output,
                    args.capture_seconds,
                )
            )

        except Exception as error:
            errors.append(
                f"websocket: {error}"
            )

            report["live_capture"] = {
                "error": str(error),
            }

    report["limitations"] = [
        (
            "The candle endpoint exposes at most 5,000 recent bars. "
            "90 days at 15m requires 8,640 bars."
        ),
        (
            "Funding is requested in time-range batches; "
            "actual returned coverage is reported."
        ),
        (
            "Trades are captured live only; "
            "this is not historical trade backfill."
        ),
        (
            "Personal fees vary by tier, staking/referral discounts "
            "and HIP-3 deployer configuration."
        ),
        (
            "HIP-3 market operator controls oracle and market "
            "operation; review deployer risk."
        ),
        (
            "No private key, wallet signing, order placement, "
            "withdrawal or account mutation is implemented."
        ),
    ]

    report["errors"] = errors

    report["status"] = (
        "completed_with_errors"
        if errors
        else "completed"
    )

    report["finished_at"] = iso()

    dump(
        output / "report.json",
        report,
    )

    print(
        json.dumps(report, indent=2)
    )

    print(
        f"Artifacts: {output}"
    )

    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())

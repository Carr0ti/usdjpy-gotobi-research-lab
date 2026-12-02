
import lzma
import struct
from datetime import date, datetime, timezone

from gotobi_lab.market_data import smoke


def test_decode_dukascopy_bi5_returns_valid_tick():
    hour_start = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)

    record = struct.pack(
        ">IIIff",
        500,
        159700,
        159690,
        1.0,
        1.0,
    )

    ticks = smoke.decode_dukascopy_bi5(lzma.compress(record), hour_start)

    assert len(ticks) == 1
    assert ticks[0]["bid"] == 159.69
    assert ticks[0]["ask"] == 159.7
    assert ticks[0]["timestamp_ms"] == smoke.utc_timestamp(
        datetime(2026, 11, 30, 12, 0, 0, 500000, tzinfo=timezone.utc)
    )


def test_decode_dukascopy_bi5_rejects_invalid_record_size():
    hour_start = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)

    try:
        smoke.decode_dukascopy_bi5(lzma.compress(b"invalid"), hour_start)
    except smoke.MarketDataError:
        pass
    else:
        raise AssertionError("Expected MarketDataError for invalid BI5 record size")


def test_normalize_bitget_candles_counts_zero_volume_and_duplicates():
    start = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    end = datetime(2026, 11, 30, 13, tzinfo=timezone.utc)
    timestamp = smoke.utc_timestamp(start)

    candles = [
        [str(timestamp), "159.70", "159.71", "159.69", "159.70", "0", "0"],
        [str(timestamp + 60_000), "159.70", "159.72", "159.70", "159.71", "2", "319.42"],
        [str(timestamp + 60_000), "159.70", "159.72", "159.70", "159.71", "2", "319.42"],
    ]

    rows, quality = smoke.normalize_bitget_candles(candles, start, end)

    assert len(rows) == 2
    assert quality["zero_volume_candle_count"] == 1
    assert quality["nonzero_volume_candle_count"] == 1
    assert quality["duplicate_timestamp_count"] == 1
    assert quality["invalid_candle_count"] == 0


def test_normalize_bitget_candles_detects_missing_minutes():
    start = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    end = datetime(2026, 11, 30, 13, tzinfo=timezone.utc)
    timestamp = smoke.utc_timestamp(start)

    candles = [
        [str(timestamp), "159.70", "159.71", "159.69", "159.70", "1", "159.70"],
        [str(timestamp + 120_000), "159.70", "159.71", "159.69", "159.70", "1", "159.70"],
    ]

    rows, quality = smoke.normalize_bitget_candles(candles, start, end)

    assert len(rows) == 2
    assert len(quality["missing_intervals"]) == 1
    assert quality["missing_intervals"][0]["missing_minutes"] == 1


def test_fetch_dukascopy_day_preserves_successful_hours(monkeypatch):
    def fake_fetch_hour(day, hour):
        if hour == 3:
            raise smoke.MarketDataError("simulated timeout")
        if hour == 4:
            return [], "not_found"

        tick_time = datetime(
            day.year,
            day.month,
            day.day,
            hour,
            0,
            tzinfo=timezone.utc,
        )
        return [
            {
                "timestamp_utc": tick_time.isoformat(),
                "timestamp_ms": smoke.utc_timestamp(tick_time),
                "bid": 159.69,
                "ask": 159.70,
                "bid_volume": 1.0,
                "ask_volume": 1.0,
            }
        ], "success"

    monkeypatch.setattr(smoke, "fetch_dukascopy_hour", fake_fetch_hour)
    monkeypatch.setattr(smoke.time, "sleep", lambda _: None)

    result = smoke.fetch_dukascopy_day(date(2026, 11, 30))

    assert len(result["ticks"]) == 23
    assert result["failed_hours"] == [3]
    assert result["missing_or_empty_hours"] == [4]
    assert result["successful_hours"] == 23

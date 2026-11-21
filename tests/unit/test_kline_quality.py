from datetime import UTC, datetime, timedelta

import pytest

from blockpulse.domain.models import BinanceKline
from blockpulse.market_data.application.quality import (
    assess_kline_quality,
    invalid_kline_open_times,
)
from blockpulse.shared.time import interval_minutes

START = datetime(2026, 11, 18, 0, tzinfo=UTC)


def _kline(hour: int, **overrides) -> BinanceKline:
    open_time = START + timedelta(hours=hour)
    fields = {
        "symbol": "ETHUSDT",
        "interval": "1h",
        "open_time": open_time,
        "close_time": open_time + timedelta(hours=1) - timedelta(milliseconds=1),
        "open_price": 2000.0,
        "high_price": 2100.0,
        "low_price": 1900.0,
        "close_price": 2050.0,
        "volume": 12.5,
        "quote_volume": 25000.0,
        "trade_count": 42,
        "taker_buy_volume": 6.2,
        "taker_buy_quote_volume": 12400.0,
        "collected_at": open_time + timedelta(hours=1),
        "raw_payload": [int(open_time.timestamp() * 1000)],
    }
    fields.update(overrides)
    return BinanceKline(**fields)


def test_interval_minutes() -> None:
    assert interval_minutes("1m") == 1
    assert interval_minutes("15m") == 15
    assert interval_minutes("1h") == 60
    assert interval_minutes("4h") == 240
    assert interval_minutes("1d") == 1_440
    assert interval_minutes("1w") == 10_080
    with pytest.raises(ValueError, match="unsupported"):
        interval_minutes("1M")


def test_complete_series_is_valid() -> None:
    candles = [_kline(h) for h in range(5)]
    report = assess_kline_quality(
        candles, symbol="ETHUSDT", interval="1h", checked_at=START + timedelta(hours=5)
    )
    assert report.valid
    assert report.expected_count == 5
    assert report.present_count == 5
    assert report.missing_count == 0
    assert report.gap_count == 0
    assert report.stale is False
    assert report.issues == ()


def test_missing_middle_candle_counts_gap_and_missing() -> None:
    candles = [_kline(h) for h in (0, 1, 3, 4)]
    report = assess_kline_quality(
        candles, symbol="ETHUSDT", interval="1h", checked_at=START + timedelta(hours=5)
    )
    assert report.valid is False
    assert report.missing_count == 1
    assert report.gap_count == 1
    assert report.missing_open_times == (START + timedelta(hours=2),)
    assert report.issues == ("missing_candles",)


def test_consecutive_missing_candles_are_one_gap() -> None:
    candles = [_kline(0), _kline(4)]
    report = assess_kline_quality(
        candles, symbol="ETHUSDT", interval="1h", checked_at=START + timedelta(hours=5)
    )
    assert report.missing_count == 3
    assert report.gap_count == 1


def test_stale_tail_is_missing_and_stale() -> None:
    candles = [_kline(h) for h in range(3)]
    report = assess_kline_quality(
        candles, symbol="ETHUSDT", interval="1h", checked_at=START + timedelta(hours=10)
    )
    assert report.stale is True
    assert "stale_candles" in report.issues
    assert report.missing_count == 7  # hours 3..9 complete by hour 10


def test_grace_interval_delays_staleness() -> None:
    candles = [_kline(0)]
    checked = START + timedelta(hours=2, minutes=30)
    strict = assess_kline_quality(
        candles, symbol="ETHUSDT", interval="1h", checked_at=checked, grace_intervals=0
    )
    lenient = assess_kline_quality(
        candles, symbol="ETHUSDT", interval="1h", checked_at=checked, grace_intervals=2
    )
    assert strict.stale is True
    assert lenient.stale is False


def test_invalid_stored_ohlc_is_flagged() -> None:
    candles = [_kline(0), _kline(1, open_price=5000.0)]
    invalid = invalid_kline_open_times(candles)
    assert invalid == {START + timedelta(hours=1)}
    report = assess_kline_quality(
        candles, symbol="ETHUSDT", interval="1h", checked_at=START + timedelta(hours=2)
    )
    assert report.invalid_ohlc_count == 1
    assert report.issues == ("invalid_ohlc_rows",)


def test_empty_series_reports_no_candles() -> None:
    report = assess_kline_quality(
        [], symbol="ETHUSDT", interval="1h", checked_at=START
    )
    assert report.valid is False
    assert report.issues == ("no_candles",)
    assert report.stale is True


def test_negative_grace_rejected() -> None:
    with pytest.raises(ValueError, match="grace_intervals"):
        assess_kline_quality(
            [_kline(0)],
            symbol="ETHUSDT",
            interval="1h",
            checked_at=START,
            grace_intervals=-1,
        )

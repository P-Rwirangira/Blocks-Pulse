import random
from datetime import UTC, datetime, timedelta

import pytest

from blockpulse.domain.models import BinanceKline
from blockpulse.market_data.application.evaluation import (
    build_manifest,
    candle_content_hash,
)

START = datetime(2026, 11, 18, tzinfo=UTC)


def _candle(index: int, symbol: str = "ETHUSDT", close: float = 2050.0) -> BinanceKline:
    open_time = START + timedelta(hours=index)
    return BinanceKline(
        symbol=symbol,
        interval="1h",
        open_time=open_time,
        close_time=open_time + timedelta(hours=1) - timedelta(milliseconds=1),
        open_price=2000.0,
        high_price=2100.0,
        low_price=1900.0,
        close_price=close,
        volume=12.5,
        quote_volume=25000.0,
        trade_count=42,
        taker_buy_volume=6.2,
        taker_buy_quote_volume=12400.0,
        collected_at=open_time + timedelta(hours=1),
        raw_payload=[index],
    )


def test_content_hash_is_order_invariant() -> None:
    candles = [_candle(i) for i in range(20)]
    shuffled = list(candles)
    random.Random(7).shuffle(shuffled)
    assert candle_content_hash(shuffled) == candle_content_hash(candles)


def test_content_hash_changes_with_any_value() -> None:
    candles = [_candle(i) for i in range(5)]
    changed = candles[:-1] + [_candle(4, close=9999.0)]
    assert candle_content_hash(changed) != candle_content_hash(candles)


def test_build_manifest_pins_range_and_counts() -> None:
    candles = [_candle(i) for i in range(10)]
    manifest = build_manifest(candles, fetched_at=START + timedelta(days=1))
    assert manifest.symbol == "ETHUSDT"
    assert manifest.interval == "1h"
    assert manifest.row_count == 10
    assert manifest.start_time == START
    assert manifest.end_time == START + timedelta(hours=9)
    assert len(manifest.content_hash) == 64
    assert len(manifest.manifest_id) == 64
    rebuilt = build_manifest(list(reversed(candles)), fetched_at=START + timedelta(days=2))
    assert rebuilt.manifest_id == manifest.manifest_id


def test_build_manifest_rejects_empty_and_mixed() -> None:
    with pytest.raises(ValueError, match="without candles"):
        build_manifest([], fetched_at=START)
    mixed = [_candle(0), _candle(1, symbol="BTCUSDT")]
    with pytest.raises(ValueError, match="one symbol and interval"):
        build_manifest(mixed, fetched_at=START)

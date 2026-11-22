import math
from datetime import UTC, datetime, timedelta

from blockpulse.domain.models import BinanceKline
from blockpulse.market_data.application.features import build_candle_features

START = datetime(2026, 11, 18, 0, tzinfo=UTC)


def _series(count: int = 200, *, skip: int | None = None, volume_of=None) -> list[BinanceKline]:
    candles = []
    for index in range(count):
        if index == skip:
            continue
        open_time = START + timedelta(hours=index)
        close = 100.0 * (1.0005**index)
        volume = volume_of(index) if volume_of else 100.0 + (index % 7)
        candles.append(
            BinanceKline(
                symbol="ETHUSDT",
                interval="1h",
                open_time=open_time,
                close_time=open_time + timedelta(hours=1) - timedelta(milliseconds=1),
                open_price=close * 0.999,
                high_price=close * 1.002,
                low_price=close * 0.998,
                close_price=close,
                volume=volume,
                quote_volume=volume * close,
                trade_count=50,
                taker_buy_volume=volume * 0.55,
                taker_buy_quote_volume=volume * close * 0.55,
                collected_at=open_time + timedelta(hours=1),
                raw_payload=[index],
            )
        )
    return candles


def _at(features, index: int, name: str):
    measured = START + timedelta(hours=index)
    return next(
        (f for f in features if f.measured_at == measured and f.feature_name == name), None
    )


def test_first_candle_has_only_point_in_time_features() -> None:
    features = build_candle_features(_series(200), interval="1h")
    names = {f.feature_name for f in features if f.measured_at == START}
    assert names == {"range_pct", "body_pct", "taker_imbalance", "avg_trade_size", "gap_prev"}
    gap = _at(features, 0, "gap_prev")
    # No predecessor exists in the series, so gap_prev is 1.0 and degraded.
    assert gap is not None and gap.value == 1.0 and gap.quality_status == "degraded"


def test_minimum_history_gates_rolling_and_z_features() -> None:
    features = build_candle_features(_series(200), interval="1h")
    assert _at(features, 24, "realized_vol_24") is not None
    assert _at(features, 24, "amihud_24") is not None
    assert _at(features, 24, "volume_ratio_24") is not None
    assert _at(features, 23, "realized_vol_24") is None
    assert _at(features, 167, "volume_z_168") is None
    assert _at(features, 168, "volume_z_168") is not None
    assert _at(features, 168, "quote_volume_z_168") is not None
    assert _at(features, 168, "trade_count_z_168") is not None


def test_known_feature_values() -> None:
    features = build_candle_features(_series(200), interval="1h")
    log_return = _at(features, 1, "log_return_1")
    assert log_return is not None
    assert math.isclose(log_return.value, math.log(1.0005), rel_tol=1e-9)
    imbalance = _at(features, 10, "taker_imbalance")
    assert imbalance is not None
    assert math.isclose(imbalance.value, 0.1, rel_tol=1e-9)
    assert imbalance.entity_id == "ETHUSDT:1h"
    assert imbalance.entity_type == "market"
    assert imbalance.chain_id == 0
    assert imbalance.window_minutes == 60
    assert len(imbalance.source_observation_ids) == 1
    zed = _at(features, 168, "volume_z_168")
    assert zed is not None
    assert len(zed.source_observation_ids) == 169


def test_volume_spike_produces_large_positive_z() -> None:
    candles = _series(200, volume_of=lambda i: 10000.0 if i == 180 else 100.0 + (i % 7))
    features = build_candle_features(candles, interval="1h")
    spike = _at(features, 180, "volume_z_168")
    assert spike is not None and spike.value > 5


def test_future_candles_do_not_change_past_features() -> None:
    full = build_candle_features(_series(200), interval="1h")
    truncated = build_candle_features(_series(180), interval="1h")
    full_by_key = {
        (f.feature_name, f.measured_at): (f.value, f.feature_id, f.quality_status) for f in full
    }
    for feature in truncated:
        key = (feature.feature_name, feature.measured_at)
        assert full_by_key[key] == (feature.value, feature.feature_id, feature.quality_status)


def test_gap_omits_log_return_marks_gap_and_degrades_windows() -> None:
    features = build_candle_features(_series(200, skip=100), interval="1h")
    assert _at(features, 101, "log_return_1") is None
    gap = _at(features, 101, "gap_prev")
    assert gap is not None and gap.value == 1.0
    assert _at(features, 101, "realized_vol_24") is None
    zed = _at(features, 180, "volume_z_168")
    assert zed is not None and zed.quality_status == "degraded"


def test_invalid_contributor_marks_features_degraded() -> None:
    bad_open = START + timedelta(hours=50)
    features = build_candle_features(
        _series(200), interval="1h", invalid_open_times=frozenset({bad_open})
    )
    own = _at(features, 50, "range_pct")
    assert own is not None and own.quality_status == "degraded"
    zed = _at(features, 168, "volume_z_168")
    assert zed is not None and zed.quality_status == "degraded"
    later = _at(features, 199, "log_return_1")
    assert later is not None and later.quality_status == "valid"


def test_zero_mad_z_is_capped_and_finite() -> None:
    flat = build_candle_features(
        _series(200, volume_of=lambda i: 100.0), interval="1h"
    )
    at_flat = _at(flat, 168, "volume_z_168")
    assert at_flat is not None and at_flat.value == 0.0

    spiked = build_candle_features(
        _series(200, volume_of=lambda i: 200.0 if i == 169 else 100.0), interval="1h"
    )
    at_spike = _at(spiked, 169, "volume_z_168")
    assert at_spike is not None and at_spike.value == 10.0
    assert all(math.isfinite(f.value) for f in spiked)


def test_empty_input_builds_no_features() -> None:
    assert build_candle_features([], interval="1h") == []


def test_zero_volume_and_trades_are_degraded_zeroes() -> None:
    candles = _series(10)
    candles[5] = candles[5].model_copy(update={"volume": 0.0, "trade_count": 0})
    features = build_candle_features(candles, interval="1h")
    imbalance = _at(features, 5, "taker_imbalance")
    assert imbalance is not None
    assert imbalance.value == 0.0 and imbalance.quality_status == "degraded"
    avg_size = _at(features, 5, "avg_trade_size")
    assert avg_size is not None
    assert avg_size.value == 0.0 and avg_size.quality_status == "degraded"

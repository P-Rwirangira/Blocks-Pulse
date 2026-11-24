from datetime import UTC, datetime, timedelta

import pytest

from blockpulse.domain.models import FeatureSnapshot
from blockpulse.market_data.application.evaluation import evaluate_fold, generate_folds
from blockpulse.market_data.application.features import CANDLE_FEATURE_NAMES
from blockpulse.shared.identity import feature_reference

START = datetime(2026, 11, 18, tzinfo=UTC)


def _timestamps(count: int) -> list[datetime]:
    return [START + timedelta(hours=i) for i in range(count)]


def test_generate_folds_respects_embargo_and_expands() -> None:
    folds = generate_folds(
        _timestamps(3000),
        train_candles=1000,
        calibration_candles=200,
        test_candles=300,
        embargo_candles=168,
    )
    assert folds
    first = folds[0]
    assert first.train_start == START
    assert first.test_start == START + timedelta(hours=1368)
    # Calibration ends exactly embargo_candles before the test block.
    assert first.test_start - first.calibration_end == timedelta(hours=169)
    assert first.embargo_start == first.calibration_end + timedelta(hours=1)
    # Consecutive, expanding, non-overlapping test blocks.
    for previous, current in zip(folds, folds[1:], strict=False):
        assert current.test_start == previous.test_end + timedelta(hours=1)
        assert current.train_end > previous.train_end


def test_generate_folds_empty_when_series_too_short() -> None:
    assert (
        generate_folds(
            _timestamps(100), train_candles=1000, calibration_candles=200, test_candles=300
        )
        == []
    )
    with pytest.raises(ValueError, match="fold candle counts"):
        generate_folds(_timestamps(10), train_candles=1, calibration_candles=1, test_candles=1)


def _feature(index: int, name: str, value: float) -> FeatureSnapshot:
    measured = START + timedelta(hours=index)
    return FeatureSnapshot(
        feature_id=feature_reference(name, "candle-v1", "ETHUSDT:1h", measured.isoformat(), 60),
        feature_name=name,
        feature_version="candle-v1",
        entity_type="market",
        entity_id="ETHUSDT:1h",
        chain_id=0,
        measured_at=measured,
        window_minutes=60,
        value=value,
        source_observation_ids=[f"src-{index}"],
    )


def _features(count: int, *, spike_at: int | None = None) -> list[FeatureSnapshot]:
    features = []
    for index in range(count):
        for name_index, name in enumerate(CANDLE_FEATURE_NAMES):
            value = ((index + name_index) % 3 - 1) * 0.01
            if index == spike_at and name == "volume_z_168":
                value = 50.0
            features.append(_feature(index, name, value))
    return features


def test_evaluate_fold_flags_spike_in_test_block() -> None:
    folds = generate_folds(
        _timestamps(400),
        train_candles=100,
        calibration_candles=50,
        test_candles=50,
        embargo_candles=10,
    )
    metrics = evaluate_fold(folds[0], _features(400, spike_at=170), interval="1h", alpha=0.05)
    assert metrics.alerts >= 1
    assert START + timedelta(hours=170) in metrics.alert_timestamps
    assert metrics.candles_scored == 50
    assert metrics.empirical_p_rate is not None


def test_evaluate_fold_clean_block_has_no_alerts() -> None:
    folds = generate_folds(
        _timestamps(400),
        train_candles=100,
        calibration_candles=50,
        test_candles=50,
        embargo_candles=10,
    )
    metrics = evaluate_fold(folds[0], _features(400), interval="1h", alpha=0.05)
    assert metrics.alerts == 0
    assert metrics.alerts_per_day == 0.0

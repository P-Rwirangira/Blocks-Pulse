from datetime import UTC, datetime, timedelta

import pytest

from blockpulse.domain.models import FeatureSnapshot
from blockpulse.market_data.application.evaluation import (
    FoldMetrics,
    SymbolEvaluation,
    evaluate_fold,
    evaluate_fold_sweep,
    generate_folds,
    render_results_report,
)
from blockpulse.market_data.application.events import KNOWN_EVENTS, EventStudyResult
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


def test_sweep_matches_single_alpha_and_is_monotone() -> None:
    folds = generate_folds(
        _timestamps(400),
        train_candles=100,
        calibration_candles=50,
        test_candles=50,
        embargo_candles=10,
    )
    features = _features(400, spike_at=170)
    swept = evaluate_fold_sweep(
        folds[0], features, interval="1h", alphas=(0.001, 0.01, 0.05, 0.5)
    )
    single = evaluate_fold(folds[0], features, interval="1h", alpha=0.05)
    assert swept[0.05].alerts == single.alerts
    assert swept[0.05].alert_timestamps == single.alert_timestamps
    assert swept[0.05].empirical_p_rate == single.empirical_p_rate
    counts = [swept[a].alerts for a in (0.001, 0.01, 0.05, 0.5)]
    assert counts == sorted(counts)


def test_evaluate_fold_with_capped_history_still_flags_spike() -> None:
    folds = generate_folds(
        _timestamps(400),
        train_candles=100,
        calibration_candles=50,
        test_candles=50,
        embargo_candles=10,
    )
    metrics = evaluate_fold(
        folds[0],
        _features(400, spike_at=170),
        interval="1h",
        alpha=0.05,
        history_candles=60,
    )
    assert metrics.alerts >= 1
    assert START + timedelta(hours=170) in metrics.alert_timestamps


def test_render_results_report_includes_manifest_folds_and_events() -> None:
    fold = FoldMetrics(
        fold_index=0,
        test_start=START,
        test_end=START + timedelta(days=30),
        candles_scored=720,
        alerts=3,
        alerts_per_day=0.1,
        l2_fire_timestamps=5,
        l3_exceedances=7,
        empirical_p_rate=0.01,
        alert_timestamps=(),
    )
    event_result = EventStudyResult(
        event=KNOWN_EVENTS[0],
        verified=True,
        evidence="candles=12 max_abs_log_return=0.061",
        hit=False,
        first_alert_at=None,
    )
    evaluation = SymbolEvaluation(
        manifest_id="m" * 64,
        content_hash="h" * 64,
        row_count=27000,
        chosen_alpha=0.01,
        sweep=((0.01, 0.5), (0.05, 3.2)),
        folds=(fold,),
        events=(event_result,),
        drift_significant=2,
        drift_features=12,
    )
    report = render_results_report(
        [("ETHUSDT", evaluation)], interval="1h", generated_at=START
    )
    assert "real data" in report
    assert "not accuracy" in report
    assert "m" * 64 in report and "h" * 64 in report
    assert "| 0 |" in report and "0.10" in report
    assert "2024-08-05 global selloff" in report
    assert "miss" not in report  # hit=False renders as the boolean, no euphemisms
    assert "| false |" in report

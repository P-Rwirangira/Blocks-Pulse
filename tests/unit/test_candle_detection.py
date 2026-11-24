from datetime import UTC, datetime, timedelta

import pytest

from blockpulse.chain_health.application.isolation_forest import IsolationForestDetector
from blockpulse.chain_health.application.vectorization import build_feature_vectors
from blockpulse.domain.models import AnomalyScore, FeatureSnapshot, HealthStatus
from blockpulse.market_data.application.detection import (
    incident_triggered,
    score_multivariate,
    score_univariate,
    split_features,
)
from blockpulse.market_data.application.features import CANDLE_FEATURE_NAMES
from blockpulse.shared.identity import feature_reference

START = datetime(2026, 11, 18, 0, tzinfo=UTC)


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
        source_observation_ids=[f"ETHUSDT:1h:{measured.isoformat()}"],
    )


def _history(count: int = 30) -> list[FeatureSnapshot]:
    # Deterministic small oscillation: median ~0, MAD ~1 for every feature.
    return [
        _feature(i, name, ((i % 3) - 1) * 1.0)
        for i in range(count)
        for name in CANDLE_FEATURE_NAMES
    ]


def test_feature_name_registry_covers_emitted_features() -> None:
    assert len(CANDLE_FEATURE_NAMES) == 12
    assert "volume_z_168" in CANDLE_FEATURE_NAMES
    assert "amihud_24" in CANDLE_FEATURE_NAMES


def test_split_features_partitions_by_batch_start() -> None:
    features = _history(5)
    history, current = split_features(features, START + timedelta(hours=3))
    assert {f.measured_at for f in history} == {
        START + timedelta(hours=h) for h in (0, 1, 2)
    }
    assert {f.measured_at for f in current} == {START + timedelta(hours=h) for h in (3, 4)}


def test_univariate_scoring_flags_spike_only() -> None:
    history = _history()
    spike_time = START + timedelta(hours=30)
    current = [
        _feature(30, name, 20.0 if name == "volume_z_168" else 0.0)
        for name in CANDLE_FEATURE_NAMES
    ]
    scores = score_univariate(history, current)
    assert scores, "spike should be detected"
    assert all(s.detected_at == spike_time for s in scores)
    assert {s.detector_name for s in scores} <= {"robust_mad", "ewma_change_point"}
    assert any(s.drivers == ["volume_z_168"] for s in scores)


def test_univariate_scoring_quiet_for_typical_values() -> None:
    history = _history()
    current = [_feature(30, name, 0.5) for name in CANDLE_FEATURE_NAMES]
    assert score_univariate(history, current) == []


def test_score_univariate_matches_legacy_detectors() -> None:
    from blockpulse.chain_health.application.baseline import detect_robust_anomalies
    from blockpulse.chain_health.application.ewma import detect_change_point_anomalies

    history = _history()
    current = [
        _feature(30, name, 20.0 if name == "volume_z_168" else 0.5)
        for name in CANDLE_FEATURE_NAMES
    ]
    legacy = [
        *detect_robust_anomalies(current, history, threshold=3.5),
        *detect_change_point_anomalies(current, history, threshold=3.0),
    ]
    fast = score_univariate(history, current)

    def key(row):
        return (
            row.detector_name,
            row.anomaly_id,
            round(row.score, 9),
            row.severity,
            tuple(row.drivers),
        )

    assert sorted(map(key, fast)) == sorted(map(key, legacy))
    assert fast  # the spike must actually fire in both implementations


def test_score_univariate_empty_inputs() -> None:
    assert score_univariate(_history(), []) == []
    calm = [_feature(30, "volume_z_168", 100.0)]
    assert score_univariate([], calm) == []  # detectors need >=3 history values


def _vectors(start: int, count: int, *, spike_at: int | None = None):
    features = []
    for index in range(start, start + count):
        for name_index, name in enumerate(CANDLE_FEATURE_NAMES):
            value = ((index + name_index) % 3 - 1) * 0.01
            if index == spike_at:
                value = 50.0
            features.append(_feature(index, name, value))
    return build_feature_vectors(features, CANDLE_FEATURE_NAMES)


def test_multivariate_flags_extreme_vector_with_small_p_value() -> None:
    train = _vectors(0, 60)
    calibration = _vectors(60, 40)
    current = _vectors(100, 2, spike_at=101)
    result = score_multivariate(train, calibration, current, alpha=0.05)
    normal_time = START + timedelta(hours=100)
    spike_time = START + timedelta(hours=101)
    assert result.p_values[spike_time] <= 0.05
    assert result.p_values[normal_time] > result.p_values[spike_time]
    assert [row.detected_at for row in result.scores] == [spike_time]
    row = result.scores[0]
    assert row.p_value is not None and row.p_value <= 0.05
    assert row.score == pytest.approx(1.0 - row.p_value)
    assert row.detector_name == "isolation_forest"


def test_multivariate_rejects_bad_alpha_and_tiny_train() -> None:
    vectors = _vectors(0, 10)
    with pytest.raises(ValueError, match="alpha"):
        score_multivariate(vectors, vectors, vectors, alpha=0.9)
    with pytest.raises(ValueError, match="alpha"):
        score_multivariate(vectors, vectors, vectors, alpha=0.0)
    with pytest.raises(ValueError):
        score_multivariate(vectors[:1], vectors, vectors, alpha=0.05)


def test_decision_scores_require_fit_and_align() -> None:
    detector = IsolationForestDetector(CANDLE_FEATURE_NAMES, contamination=0.05)
    vectors = _vectors(0, 10)
    with pytest.raises(RuntimeError, match="must be fitted"):
        detector.decision_scores(vectors)
    detector.fit(vectors)
    scores = detector.decision_scores(vectors)
    assert len(scores) == len(vectors)
    assert all(0.0 <= score <= 1.0 for score in scores)
    assert detector.decision_scores([]) == []


def _score_row(detector: str, severity: HealthStatus, score: float = 0.5) -> AnomalyScore:
    return AnomalyScore(
        anomaly_id=f"{detector}-1",
        detector_name=detector,
        detector_version="v1",
        entity_type="market",
        entity_id="ETHUSDT:1h",
        chain_id=0,
        detected_at=START,
        score=score,
        severity=severity,
        drivers=["volume_z_168"],
        feature_ids=["f-1"],
        p_value=0.001 if detector == "isolation_forest" else None,
    )


def test_incident_triggered_ensemble_policy() -> None:
    warning_l2 = _score_row("robust_mad", HealthStatus.WARNING)
    critical_l2 = _score_row("robust_mad", HealthStatus.CRITICAL, score=0.9)
    l3 = _score_row("isolation_forest", HealthStatus.WARNING)

    assert incident_triggered([]) is None
    assert incident_triggered([l3]) is None  # L3 alone: persisted, no incident
    assert incident_triggered([warning_l2]) is None  # L2 warning alone: no incident
    combined = incident_triggered([warning_l2, l3])
    assert combined is not None and combined.detector_name == "robust_mad"
    bypass = incident_triggered([critical_l2])
    assert bypass is not None and bypass.severity is HealthStatus.CRITICAL
    upgraded = incident_triggered(
        [warning_l2, _score_row("ewma_change_point", HealthStatus.CRITICAL)]
    )
    assert upgraded is not None and upgraded.severity is HealthStatus.CRITICAL

from datetime import UTC, datetime, timedelta

from blockpulse.domain.models import FeatureSnapshot
from blockpulse.market_data.application.detection import score_univariate, split_features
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


def test_univariate_scoring_empty_inputs() -> None:
    assert score_univariate(_history(), []) == []
    calm = [_feature(30, "volume_z_168", 100.0)]
    assert score_univariate([], calm) == []  # detectors need >=3 history values

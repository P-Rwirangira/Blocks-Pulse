from datetime import UTC, datetime, timedelta

import pytest

from blockpulse.domain.models import FeatureSnapshot
from blockpulse.market_data.application.drift import (
    compute_feature_drift,
    population_stability_index,
    psi_level,
)
from blockpulse.shared.identity import feature_reference

START = datetime(2026, 11, 18, tzinfo=UTC)


def test_identical_distributions_have_zero_psi() -> None:
    values = [float(i) for i in range(100)]
    assert population_stability_index(values, list(values)) == pytest.approx(0.0, abs=1e-9)


def test_shifted_distribution_has_large_psi() -> None:
    reference = [float(i) for i in range(100)]
    current = [float(i + 100) for i in range(100)]
    psi = population_stability_index(reference, current)
    assert psi > 0.25
    assert psi_level(psi) == "significant"


def test_psi_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="required"):
        population_stability_index([], [1.0])
    with pytest.raises(ValueError, match="bins"):
        population_stability_index([1.0], [1.0], bins=1)
    with pytest.raises(ValueError, match="finite"):
        population_stability_index([1.0, float("inf")], [1.0])


def test_constant_reference_degenerate_cases() -> None:
    assert population_stability_index([5.0] * 20, [5.0] * 10) == 0.0
    assert population_stability_index([5.0] * 20, [6.0] * 10) == 10.0


def test_psi_levels() -> None:
    assert psi_level(0.01) == "stable"
    assert psi_level(0.1) == "moderate"
    assert psi_level(0.25) == "significant"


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
        source_observation_ids=["src-1"],
    )


def test_compute_feature_drift_groups_by_name() -> None:
    reference = [
        _feature(i, name, float(i)) for i in range(20) for name in ("a", "b")
    ]
    current = [_feature(100 + i, "a", float(i)) for i in range(20)] + [
        _feature(100 + i, "b", float(i + 100)) for i in range(20)
    ]
    reports = compute_feature_drift(reference, current, computed_at=START)
    by_name = {r.feature_name: r for r in reports}
    assert set(by_name) == {"a", "b"}
    assert by_name["a"].psi == pytest.approx(0.0, abs=1e-9)
    assert by_name["b"].psi > 0.25
    assert by_name["a"].entity_id == "ETHUSDT:1h"
    assert by_name["a"].level == "stable"

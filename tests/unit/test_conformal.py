import random

import pytest

from blockpulse.chain_health.application.conformal import ConformalCalibrator


def test_p_value_is_monotone_and_bounded() -> None:
    calibrator = ConformalCalibrator.fit([1.0, 2.0, 3.0, 4.0])
    assert calibrator.p_value(0.0) == 1.0
    assert calibrator.p_value(2.5) == 0.6  # (1 + #{3,4}) / 5
    assert calibrator.p_value(4.0) == 0.4
    assert calibrator.p_value(100.0) == 0.2  # minimum attainable: 1/(n+1)
    assert calibrator.count == 4


def test_p_values_are_uniform_under_exchangeability() -> None:
    rng = random.Random(42)
    population = [rng.random() for _ in range(2000)]
    calibrator = ConformalCalibrator.fit(population[:1000])
    test_scores = population[1000:]
    fraction_below = sum(calibrator.p_value(s) <= 0.05 for s in test_scores) / len(test_scores)
    assert 0.02 <= fraction_below <= 0.08


def test_threshold_matches_p_value_policy() -> None:
    calibrator = ConformalCalibrator.fit([float(i) for i in range(100)])
    threshold = calibrator.threshold(0.05)
    assert calibrator.p_value(threshold) <= 0.05
    assert calibrator.p_value(threshold - 1) > 0.05 or threshold == 0.0


def test_threshold_unattainable_alpha_returns_inf() -> None:
    calibrator = ConformalCalibrator.fit([1.0, 2.0, 3.0])
    assert calibrator.threshold(0.01) == float("inf")  # min p is 0.25


def test_invalid_inputs_rejected() -> None:
    with pytest.raises(ValueError, match="required"):
        ConformalCalibrator.fit([])
    with pytest.raises(ValueError, match="finite"):
        ConformalCalibrator.fit([1.0, float("nan")])
    calibrator = ConformalCalibrator.fit([1.0])
    with pytest.raises(ValueError, match="finite"):
        calibrator.p_value(float("inf"))
    with pytest.raises(ValueError, match="alpha"):
        calibrator.threshold(0.0)
    with pytest.raises(ValueError, match="alpha"):
        calibrator.threshold(1.5)

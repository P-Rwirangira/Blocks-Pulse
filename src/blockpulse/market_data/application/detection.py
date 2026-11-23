"""Layered anomaly scoring over stored candle features.

L2 univariate detectors (robust MAD and EWMA change-point) are reused from
``chain_health`` unchanged: they operate on ``FeatureSnapshot`` sequences
and emit traceable ``AnomalyScore`` rows. L3 calibrated multivariate
scoring lives in this module as well (see ``score_multivariate``).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from blockpulse.chain_health.application.baseline import detect_robust_anomalies
from blockpulse.chain_health.application.conformal import ConformalCalibrator
from blockpulse.chain_health.application.ewma import detect_change_point_anomalies
from blockpulse.chain_health.application.isolation_forest import IsolationForestDetector
from blockpulse.domain.models import AnomalyScore, FeatureSnapshot, FeatureVector, HealthStatus
from blockpulse.market_data.application.features import CANDLE_FEATURE_NAMES
from blockpulse.shared.identity import feature_reference
from blockpulse.shared.time import ensure_utc

MAD_THRESHOLD = 3.5
EWMA_THRESHOLD = 3.0


def split_features(
    features: Sequence[FeatureSnapshot], batch_start: datetime
) -> tuple[list[FeatureSnapshot], list[FeatureSnapshot]]:
    """Split features into (history, current) at ``batch_start`` (measured_at)."""

    start = ensure_utc(batch_start)
    history = [f for f in features if ensure_utc(f.measured_at) < start]
    current = [f for f in features if ensure_utc(f.measured_at) >= start]
    return history, current


def score_univariate(
    history: Sequence[FeatureSnapshot],
    current: Sequence[FeatureSnapshot],
    *,
    mad_threshold: float = MAD_THRESHOLD,
    ewma_threshold: float = EWMA_THRESHOLD,
) -> list[AnomalyScore]:
    """Run the MAD and EWMA detectors of ``current`` against ``history``."""

    if not current:
        return []
    return [
        *detect_robust_anomalies(current, history, threshold=mad_threshold),
        *detect_change_point_anomalies(current, history, threshold=ewma_threshold),
    ]


@dataclass(frozen=True)
class MultivariateResult:
    """Calibrated L3 output: exceedance rows plus a p-value per scored candle."""

    scores: list[AnomalyScore]
    p_values: dict[datetime, float]


def score_multivariate(
    train: Sequence[FeatureVector],
    calibration: Sequence[FeatureVector],
    current: Sequence[FeatureVector],
    *,
    alpha: float = 0.01,
    contamination: float = 0.01,
    random_state: int = 42,
) -> MultivariateResult:
    """Fit IsolationForest on ``train``, calibrate on ``calibration``, score ``current``.

    Emits an ``AnomalyScore`` (with ``p_value`` set and ``score = 1 - p``)
    only for current vectors whose conformal p-value is at most ``alpha``.
    """

    if not 0 < alpha <= 0.5:
        raise ValueError("alpha must be in (0, 0.5]")
    detector = IsolationForestDetector(
        CANDLE_FEATURE_NAMES,
        contamination=contamination,
        random_state=random_state,
    )
    detector.fit(train)
    calibrator = ConformalCalibrator.fit(detector.decision_scores(calibration))
    current_scores = detector.decision_scores(current)

    p_values: dict[datetime, float] = {}
    rows: list[AnomalyScore] = []
    for vector, normalized in zip(current, current_scores, strict=True):
        p_value = calibrator.p_value(normalized)
        p_values[ensure_utc(vector.measured_at)] = p_value
        if p_value > alpha:
            continue
        rows.append(
            AnomalyScore(
                anomaly_id=feature_reference(
                    detector.name,
                    detector.version,
                    vector.vector_id,
                    ensure_utc(vector.measured_at).isoformat(),
                    0,
                ),
                detector_name=detector.name,
                detector_version=detector.version,
                entity_type=vector.entity_type,
                entity_id=vector.entity_id,
                chain_id=vector.chain_id,
                detected_at=ensure_utc(vector.measured_at),
                score=1.0 - p_value,
                severity=HealthStatus.CRITICAL if p_value <= 0.001 else HealthStatus.WARNING,
                drivers=list(CANDLE_FEATURE_NAMES),
                feature_ids=list(vector.feature_ids.values()),
                quality_status=vector.quality_status,
                p_value=p_value,
            )
        )
    return MultivariateResult(scores=rows, p_values=p_values)

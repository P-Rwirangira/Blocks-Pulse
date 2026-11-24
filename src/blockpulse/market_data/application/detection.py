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


def incident_triggered(rows: Sequence[AnomalyScore]) -> AnomalyScore | None:
    """Apply the ensemble incident policy to one candle's detector rows.

    Fires when a calibrated L3 exceedance and at least one L2 detector fire
    together, or when any L2 detector fires at critical severity. Returns
    the highest-scoring L2 row (severity upgraded if any row is critical)
    as the incident source, else ``None``. Shared by the operational worker
    and offline evaluation so the policy cannot drift between them.
    """

    l2_rows = [row for row in rows if row.detector_name != "isolation_forest"]
    if not l2_rows:
        return None
    has_l3 = any(row.detector_name == "isolation_forest" for row in rows)
    has_l2_critical = any(row.severity is HealthStatus.CRITICAL for row in l2_rows)
    if not has_l3 and not has_l2_critical:
        return None
    severity = (
        HealthStatus.CRITICAL
        if any(row.severity is HealthStatus.CRITICAL for row in rows)
        else HealthStatus.WARNING
    )
    return max(l2_rows, key=lambda row: row.score).model_copy(update={"severity": severity})


@dataclass(frozen=True)
class MultivariateResult:
    """Calibrated L3 output: exceedance rows plus a p-value per scored candle."""

    scores: list[AnomalyScore]
    p_values: dict[datetime, float]


def calibrate_multivariate(
    train: Sequence[FeatureVector],
    calibration: Sequence[FeatureVector],
    current: Sequence[FeatureVector],
    *,
    contamination: float = 0.01,
    random_state: int = 42,
) -> dict[datetime, float]:
    """Fit IsolationForest once and return a conformal p-value per current vector.

    P-values do not depend on any alert alpha, so callers sweeping alpha can
    reuse one calibration instead of refitting per alpha value.
    """

    detector = IsolationForestDetector(
        CANDLE_FEATURE_NAMES,
        contamination=contamination,
        random_state=random_state,
    )
    detector.fit(train)
    calibrator = ConformalCalibrator.fit(detector.decision_scores(calibration))
    current_scores = detector.decision_scores(current)
    return {
        ensure_utc(vector.measured_at): calibrator.p_value(normalized)
        for vector, normalized in zip(current, current_scores, strict=True)
    }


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
    p_values = calibrate_multivariate(
        train, calibration, current, contamination=contamination, random_state=random_state
    )
    rows: list[AnomalyScore] = []
    for vector in current:
        p_value = p_values[ensure_utc(vector.measured_at)]
        if p_value > alpha:
            continue
        rows.append(
            AnomalyScore(
                anomaly_id=feature_reference(
                    IsolationForestDetector.name,
                    IsolationForestDetector.version,
                    vector.vector_id,
                    ensure_utc(vector.measured_at).isoformat(),
                    0,
                ),
                detector_name=IsolationForestDetector.name,
                detector_version=IsolationForestDetector.version,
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

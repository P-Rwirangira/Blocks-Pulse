"""Layered anomaly scoring over stored candle features.

L2 univariate detectors (robust MAD and EWMA change-point) replicate the
``chain_health`` implementations' semantics exactly (same thresholds,
scores, severities, and anomaly IDs) with history statistics precomputed
once per run instead of per current feature. L3 calibrated multivariate
scoring lives in this module as well (see ``score_multivariate``).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from math import sqrt
from statistics import median

from blockpulse.chain_health.application.baseline import BASELINE_VERSION
from blockpulse.chain_health.application.conformal import ConformalCalibrator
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
    ewma_alpha: float = 0.2,
) -> list[AnomalyScore]:
    """Run MAD + EWMA detectors, precomputing history statistics once.

    Semantics (thresholds, scores, severities, anomaly IDs) match
    ``chain_health.application.baseline.detect_robust_anomalies`` and
    ``ewma.detect_change_point_anomalies`` exactly; only the repeated
    per-feature history reductions are hoisted out of the per-current loop.
    """

    if mad_threshold <= 0 or ewma_threshold <= 0:
        raise ValueError("thresholds must be positive")
    if not 0 < ewma_alpha <= 1:
        raise ValueError("alpha must be in (0, 1]")
    if not current:
        return []

    grouped: dict[tuple[str, str], list[float]] = {}
    for feature in sorted(history, key=lambda f: ensure_utc(f.measured_at)):
        grouped.setdefault((feature.entity_id, feature.feature_name), []).append(
            float(feature.value)
        )
    # (center, mad, ewma_baseline, mean, pstdev) per feature, computed once.
    stats: dict[tuple[str, str], tuple[float, float, float, float, float]] = {}
    for key, values in grouped.items():
        if len(values) < 3:
            continue
        center = median(values)
        mad = median([abs(value - center) for value in values])
        baseline = values[0]
        for value in values[1:]:
            baseline = ewma_alpha * value + (1 - ewma_alpha) * baseline
        mean = sum(values) / len(values)
        variance = sum((value - mean) ** 2 for value in values) / len(values)
        stats[key] = (center, mad, baseline, mean, sqrt(variance))

    mad_results: list[AnomalyScore] = []
    ewma_results: list[AnomalyScore] = []
    for feature in current:
        entry = stats.get((feature.entity_id, feature.feature_name))
        if entry is None:
            continue
        center, mad, baseline, _mean, deviation = entry
        value = float(feature.value)
        if mad == 0:
            z_score = 0.0 if value == center else float("inf")
        else:
            z_score = abs(value - center) / (1.4826 * mad)
        if z_score >= mad_threshold:
            score = 1.0 if z_score == float("inf") else min(1.0, z_score / 10)
            mad_results.append(
                AnomalyScore(
                    anomaly_id=feature_reference(
                        "robust_anomaly",
                        BASELINE_VERSION,
                        feature.feature_id,
                        feature.measured_at.isoformat(),
                        0,
                    ),
                    detector_name="robust_mad",
                    detector_version=BASELINE_VERSION,
                    entity_type=feature.entity_type,
                    entity_id=feature.entity_id,
                    chain_id=feature.chain_id,
                    detected_at=feature.measured_at,
                    score=score,
                    severity=HealthStatus.CRITICAL if score >= 0.8 else HealthStatus.WARNING,
                    drivers=[feature.feature_name],
                    feature_ids=[feature.feature_id],
                    quality_status=feature.quality_status,
                )
            )
        if deviation == 0:
            units = 0.0 if value == baseline else float("inf")
        else:
            units = abs(value - baseline) / deviation
        if units >= ewma_threshold:
            score = 1.0 if units == float("inf") else min(1.0, units / 10)
            ewma_results.append(
                AnomalyScore(
                    anomaly_id=feature_reference(
                        "ewma_change_point",
                        "ewma-v1",
                        feature.feature_id,
                        feature.measured_at.isoformat(),
                        0,
                    ),
                    detector_name="ewma_change_point",
                    detector_version="ewma-v1",
                    entity_type=feature.entity_type,
                    entity_id=feature.entity_id,
                    chain_id=feature.chain_id,
                    detected_at=feature.measured_at,
                    score=score,
                    severity=HealthStatus.CRITICAL if score >= 0.8 else HealthStatus.WARNING,
                    drivers=[feature.feature_name],
                    feature_ids=[feature.feature_id],
                    quality_status=feature.quality_status,
                )
            )
    return [*mad_results, *ewma_results]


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

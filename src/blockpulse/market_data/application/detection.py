"""Layered anomaly scoring over stored candle features.

L2 univariate detectors (robust MAD and EWMA change-point) are reused from
``chain_health`` unchanged: they operate on ``FeatureSnapshot`` sequences
and emit traceable ``AnomalyScore`` rows. L3 calibrated multivariate
scoring lives in this module as well (see ``score_multivariate``).
"""

from collections.abc import Sequence
from datetime import datetime

from blockpulse.chain_health.application.baseline import detect_robust_anomalies
from blockpulse.chain_health.application.ewma import detect_change_point_anomalies
from blockpulse.domain.models import AnomalyScore, FeatureSnapshot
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

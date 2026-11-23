"""Split-conformal calibration for anomaly detector scores.

Higher nonconformity scores are more anomalous. Given calibration scores
from held-out normal-ish data, ``p_value(score)`` returns the finite-sample
conformal p-value ``(1 + #{calibration >= score}) / (n + 1)``: under
exchangeability, P(p <= alpha) <= alpha, so alerting at ``p <= alpha``
controls the false-alarm rate at level ``alpha`` by construction.
"""

import math
from bisect import bisect_left
from collections.abc import Sequence


class ConformalCalibrator:
    """Immutable calibrator over a sorted set of calibration scores."""

    def __init__(self, scores: Sequence[float]) -> None:
        if not scores:
            raise ValueError("calibration scores are required")
        values = [float(score) for score in scores]
        if any(not math.isfinite(value) for value in values):
            raise ValueError("calibration scores must be finite")
        self._scores = sorted(values)

    @classmethod
    def fit(cls, scores: Sequence[float]) -> "ConformalCalibrator":
        """Fit a calibrator on held-out nonconformity scores."""

        return cls(scores)

    @property
    def count(self) -> int:
        """Number of calibration scores."""

        return len(self._scores)

    def p_value(self, score: float) -> float:
        """Return the conformal p-value for one new nonconformity score."""

        if not math.isfinite(score):
            raise ValueError("score must be finite")
        greater_or_equal = len(self._scores) - bisect_left(self._scores, float(score))
        return (1 + greater_or_equal) / (len(self._scores) + 1)

    def threshold(self, alpha: float) -> float:
        """Return the smallest score whose p-value is <= ``alpha``.

        Returns ``inf`` when no finite score can reach ``alpha`` with this
        calibration set size (minimum attainable p-value is ``1/(n+1)``).
        """

        if not 0 < alpha <= 1:
            raise ValueError("alpha must be in (0, 1]")
        # p <= alpha  <=>  1 + #{s >= score} <= alpha * (n + 1)
        allowed_above = int(alpha * (len(self._scores) + 1)) - 1
        if allowed_above < 0:
            return math.inf
        index = len(self._scores) - allowed_above
        return self._scores[max(index, 0)]

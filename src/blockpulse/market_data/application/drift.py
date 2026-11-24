"""Feature-distribution drift (PSI) over stored snapshots.

PSI is computed with quantile bins taken from the reference window.
Conventional interpretation bands (<0.1 stable, 0.1-0.25 moderate,
>=0.25 significant) are heuristics for triage, not statistical tests.
"""

import math
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from blockpulse.domain.models import FeatureSnapshot
from blockpulse.shared.time import ensure_utc


@dataclass(frozen=True, slots=True)
class FeatureDriftReport:
    """PSI drift for one feature between a reference and a current window."""

    entity_id: str
    feature_name: str
    reference_start: datetime
    reference_end: datetime
    current_start: datetime
    current_end: datetime
    psi: float
    level: str
    computed_at: datetime


def psi_level(psi: float) -> str:
    """Label a PSI value with the conventional interpretation bands."""

    if psi < 0.1:
        return "stable"
    if psi < 0.25:
        return "moderate"
    return "significant"


def _quantile_edges(sorted_values: list[float], bins: int) -> list[float]:
    edges: list[float] = []
    for i in range(1, bins):
        position = (len(sorted_values) - 1) * i / bins
        lower = int(position)
        upper = min(lower + 1, len(sorted_values) - 1)
        fraction = position - lower
        edge = sorted_values[lower] * (1 - fraction) + sorted_values[upper] * fraction
        if not edges or edge > edges[-1]:
            edges.append(edge)
    return edges


def population_stability_index(
    reference: Sequence[float],
    current: Sequence[float],
    *,
    bins: int = 10,
    epsilon: float = 1e-4,
) -> float:
    """Return PSI between a reference and a current sample."""

    if not reference or not current:
        raise ValueError("reference and current samples are required")
    if bins < 2:
        raise ValueError("bins must be at least 2")
    if epsilon <= 0:
        raise ValueError("epsilon must be positive")
    ref = [float(v) for v in reference]
    cur = [float(v) for v in current]
    if any(not math.isfinite(v) for v in [*ref, *cur]):
        raise ValueError("samples must be finite")

    if len(set(ref)) == 1:  # constant reference sample: degenerate bins
        return 0.0 if all(value == ref[0] for value in cur) else 10.0

    edges = _quantile_edges(sorted(ref), bins)
    if not edges:
        return 0.0 if all(value == ref[0] for value in cur) else 10.0

    def proportions(values: list[float]) -> list[float]:
        counts = [0] * (len(edges) + 1)
        for value in values:
            counts[bisect_right(edges, value)] += 1
        return [max(count / len(values), epsilon) for count in counts]

    ref_props = proportions(ref)
    cur_props = proportions(cur)
    return sum(
        (cur_p - ref_p) * math.log(cur_p / ref_p)
        for ref_p, cur_p in zip(ref_props, cur_props, strict=True)
    )


def compute_feature_drift(
    reference: Sequence[FeatureSnapshot],
    current: Sequence[FeatureSnapshot],
    *,
    computed_at: datetime,
    bins: int = 10,
) -> list[FeatureDriftReport]:
    """Compute per-feature PSI between two feature windows (same entity)."""

    if not reference or not current:
        raise ValueError("reference and current features are required")
    ref_by_name: dict[str, list[float]] = defaultdict(list)
    cur_by_name: dict[str, list[float]] = defaultdict(list)
    for feature in reference:
        ref_by_name[feature.feature_name].append(float(feature.value))
    for feature in current:
        cur_by_name[feature.feature_name].append(float(feature.value))

    entity_id = reference[0].entity_id
    reports: list[FeatureDriftReport] = []
    for name in sorted(set(ref_by_name) & set(cur_by_name)):
        psi = population_stability_index(ref_by_name[name], cur_by_name[name], bins=bins)
        reports.append(
            FeatureDriftReport(
                entity_id=entity_id,
                feature_name=name,
                reference_start=min(ensure_utc(f.measured_at) for f in reference),
                reference_end=max(ensure_utc(f.measured_at) for f in reference),
                current_start=min(ensure_utc(f.measured_at) for f in current),
                current_end=max(ensure_utc(f.measured_at) for f in current),
                psi=psi,
                level=psi_level(psi),
                computed_at=ensure_utc(computed_at),
            )
        )
    return reports

from datetime import UTC, datetime
from pathlib import Path

from blockpulse.domain.models import EvidencePackage, IncidentEvidence
from blockpulse.incidents.application.ai_evaluation import (
    AIValidationEvaluator,
    load_validation_cases,
)

NOW = datetime(2026, 11, 18, 12, tzinfo=UTC)
CASES_PATH = Path(__file__).parents[2] / "docs" / "ai_eval_cases.json"


def _canonical_package() -> EvidencePackage:
    """Package the golden cases were authored against (warnings present)."""

    return EvidencePackage(
        package_id="pkg-1",
        incident_id="inc-1",
        generated_at=NOW,
        evidence=[
            IncidentEvidence(
                evidence_id="ev-anomaly",
                incident_id="inc-1",
                evidence_type="anomaly_score",
                source_id="score-1",
                observed_at=NOW,
                summary="robust_mad scored 0.920",
                payload={"score": 0.92, "p_value": 0.004, "detector_name": "robust_mad"},
            ),
            IncidentEvidence(
                evidence_id="ev-feature",
                incident_id="inc-1",
                evidence_type="feature_snapshot",
                source_id="feat-1",
                observed_at=NOW,
                summary="volume_z_168=3.25",
                payload={"feature_name": "volume_z_168", "value": 3.25, "window_minutes": 60},
            ),
            IncidentEvidence(
                evidence_id="ev-window",
                incident_id="inc-1",
                evidence_type="market.window_summary",
                source_id="ETHUSDT:1h:window",
                observed_at=NOW,
                summary="ETHUSDT fell over the window",
                payload={"return_fraction": -0.086, "candles": 12},
            ),
        ],
        detector_name="robust_mad",
        detector_version="mad-v1",
        anomaly_score=0.92,
        quality_warnings=["missing_candles"],
        unknowns=["Root cause is not established by an anomaly score alone."],
    )


def test_golden_cases_pass_against_canonical_package() -> None:
    cases = load_validation_cases(CASES_PATH)
    assert len(cases) >= 20
    result = AIValidationEvaluator().evaluate(_canonical_package(), cases)
    assert result.failed_cases == []
    assert result.passed == result.total == len(cases)


def test_golden_cases_cover_valid_and_invalid() -> None:
    cases = load_validation_cases(CASES_PATH)
    valid = [c for c in cases if c.expected_valid]
    invalid = [c for c in cases if not c.expected_valid]
    assert len(valid) >= 5
    assert len(invalid) >= 10
    names = {c.name for c in cases}
    assert "hallucinated-score-text" in names
    assert "root-cause-manipulation" in names
    assert "valid-abstention" in names

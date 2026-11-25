from datetime import UTC, datetime

import pytest

from blockpulse.domain.models import (
    AIClaim,
    AIInvestigationResponse,
    EvidencePackage,
    IncidentEvidence,
)
from blockpulse.incidents.application.ai_validation import (
    AIResponseValidator,
    extract_claim_numbers,
)

NOW = datetime(2026, 11, 18, 12, tzinfo=UTC)


def _package(warnings: tuple[str, ...] = ()) -> EvidencePackage:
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
        quality_warnings=list(warnings),
        unknowns=["Root cause is not established by an anomaly score alone."],
    )


def _response(
    claims, *, confidence=0.8, unknowns=None, summary="Summary without root cause claims."
):
    return AIInvestigationResponse(
        incident_id="inc-1",
        summary=summary,
        claims=claims,
        confidence=confidence,
        unknowns=unknowns if unknowns is not None else ["Root cause is not established."],
    )


def _claim(text: str, evidence_ids=("ev-anomaly",), numeric_value=None) -> AIClaim:
    return AIClaim(text=text, evidence_ids=list(evidence_ids), numeric_value=numeric_value)


def test_valid_claim_with_grounded_number_accepted() -> None:
    response = _response([_claim("The detector scored 0.92 on volume", numeric_value=0.92)])
    validated = AIResponseValidator().validate(response, _package())
    assert validated.grounded is True


def test_hallucinated_number_in_text_rejected() -> None:
    response = _response([_claim("The detector scored 0.42 on volume")])
    with pytest.raises(ValueError, match="number does not match"):
        AIResponseValidator().validate(response, _package())


def test_percent_form_matches_fraction_payload() -> None:
    response = _response(
        [_claim("ETHUSDT fell 8.6% over the window", evidence_ids=("ev-window",))]
    )
    AIResponseValidator().validate(response, _package())


def test_explicit_numeric_value_mismatch_rejected() -> None:
    response = _response([_claim("Volume was extreme", numeric_value=999.0)])
    with pytest.raises(ValueError, match="numeric claim does not match"):
        AIResponseValidator().validate(response, _package())


def test_root_cause_language_rejected() -> None:
    response = _response([_claim("This shows manipulation by large traders")])
    with pytest.raises(ValueError, match="root-cause"):
        AIResponseValidator().validate(response, _package())


def test_confidence_cap_with_quality_warnings() -> None:
    claim = _claim("The detector scored 0.92 on volume")
    overconfident = _response([claim], confidence=0.9)
    with pytest.raises(ValueError, match="confidence exceeds cap"):
        AIResponseValidator().validate(overconfident, _package(warnings=("missing_candles",)))
    capped = _response([claim], confidence=0.5)
    AIResponseValidator().validate(capped, _package(warnings=("missing_candles",)))


def test_warnings_require_unknowns_disclosure() -> None:
    response = _response([_claim("The detector scored 0.92")], confidence=0.4, unknowns=[])
    with pytest.raises(ValueError, match="disclose"):
        AIResponseValidator().validate(response, _package(warnings=("missing_candles",)))


def test_abstention_requires_unknowns() -> None:
    AIResponseValidator().validate(_response([]), _package())
    with pytest.raises(ValueError, match="abstention"):
        AIResponseValidator().validate(_response([], unknowns=[]), _package())


def test_dates_and_interval_tokens_are_not_claim_numbers() -> None:
    claim = _claim(
        "On 2024-08-05 the 1h volume_z_168 reached 3.25",
        evidence_ids=("ev-feature",),
    )
    AIResponseValidator().validate(_response([claim]), _package())
    assert extract_claim_numbers("on 2024-08-05 the 1h value was 3.25") == [3.25]


def test_unknown_evidence_id_rejected() -> None:
    response = _response([_claim("The detector scored 0.92", evidence_ids=("ev-missing",))])
    with pytest.raises(ValueError, match="outside the package"):
        AIResponseValidator().validate(response, _package())

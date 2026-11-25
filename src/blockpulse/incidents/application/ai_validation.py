"""Validation controls for evidence-grounded AI investigation responses (v2).

A response is accepted only if every material claim cites evidence inside
the package, every number appearing in claim text matches a numeric value
in the cited payloads (percent forms like ``8.6%`` additionally match the
fraction ``0.086``), no root-cause accusation language is present, and —
when the package carries quality warnings — unknowns are disclosed and
confidence is capped at 0.5. A claim-free response is a valid *abstention*
only when it states what is unknown.
"""

import re
from math import isclose, isfinite
from typing import Any, Protocol

from blockpulse.domain.models import AIInvestigationResponse, EvidencePackage

CONFIDENCE_CAP_WITH_WARNINGS = 0.5

_ROOT_CAUSE_PATTERNS = (
    r"\bmanipulat\w*\b",
    r"\bwash trading\b",
    r"\binsider trading\b",
    r"\bfraud\w*\b",
    r"\bcriminal\w*\b",
    r"\billegal\w*\b",
    r"\bproof of\b",
    r"\bdeliberately\b",
)
_ROOT_CAUSE_RE = re.compile("|".join(_ROOT_CAUSE_PATTERNS), re.IGNORECASE)
_DATE_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?"
)
_TIME_RE = re.compile(r"\b\d{2}:\d{2}(?::\d{2})?\b")
_NUMBER_RE = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?![\w])")


class AIValidationMetricsSink(Protocol):
    """Application port for AI validation telemetry."""

    def observe_ai_validation(self, state: str) -> None:
        """Record accepted or rejected validation."""


def extract_claim_numbers(text: str) -> list[float]:
    """Extract standalone numbers from claim text.

    ISO dates/times are stripped first, and numbers glued to unit letters
    (``1h``, ``30d``) are ignored, so only standalone quantities count.
    """

    cleaned = _TIME_RE.sub(" ", _DATE_RE.sub(" ", text))
    return [float(match.group(0)) for match in _NUMBER_RE.finditer(cleaned)]


def _numeric_leaves(payload: Any) -> list[float]:
    values: list[float] = []
    if isinstance(payload, bool):
        return values
    if isinstance(payload, (int, float)):
        if isfinite(float(payload)):
            values.append(float(payload))
    elif isinstance(payload, dict):
        for item in payload.values():
            values.extend(_numeric_leaves(item))
    elif isinstance(payload, (list, tuple)):
        for item in payload:
            values.extend(_numeric_leaves(item))
    return values


def _matches_any(value: float, leaves: list[float], tolerance: float) -> bool:
    candidates = [value, value / 100.0, -value / 100.0]
    return any(
        isclose(candidate, leaf, abs_tol=max(tolerance, abs(leaf) * 1e-6))
        for candidate in candidates
        for leaf in leaves
    )


class AIResponseValidator:
    """Reject unsupported citations, numbers, and causal claims."""

    def validate(
        self,
        response: AIInvestigationResponse,
        package: EvidencePackage,
        *,
        numeric_tolerance: float = 1e-6,
        metrics: AIValidationMetricsSink | None = None,
    ) -> AIInvestigationResponse:
        try:
            self._validate(response, package, numeric_tolerance)
        except ValueError:
            if metrics is not None:
                metrics.observe_ai_validation("rejected")
            raise
        if metrics is not None:
            metrics.observe_ai_validation("accepted")
        return response.model_copy(update={"grounded": True})

    def _validate(
        self,
        response: AIInvestigationResponse,
        package: EvidencePackage,
        numeric_tolerance: float,
    ) -> None:
        if response.incident_id != package.incident_id:
            raise ValueError("AI response incident does not match evidence package")
        for text in [response.summary, *response.possible_explanations]:
            if _ROOT_CAUSE_RE.search(text):
                raise ValueError("response contains unsupported root-cause language")
        if package.quality_warnings and response.confidence > CONFIDENCE_CAP_WITH_WARNINGS:
            raise ValueError("confidence exceeds cap when quality warnings are present")
        if package.quality_warnings and not response.unknowns:
            raise ValueError("AI response must disclose package quality warnings")
        if not response.claims:
            if not response.unknowns:
                raise ValueError("abstention must state what is unknown")
            return

        evidence_by_id = {item.evidence_id: item for item in package.evidence}
        for claim in response.claims:
            if _ROOT_CAUSE_RE.search(claim.text):
                raise ValueError("AI claim contains unsupported root-cause language")
            if any(evidence_id not in evidence_by_id for evidence_id in claim.evidence_ids):
                raise ValueError("AI claim cites evidence outside the package")
            leaves: list[float] = []
            for evidence_id in claim.evidence_ids:
                leaves.extend(_numeric_leaves(evidence_by_id[evidence_id].payload))
            if claim.numeric_value is not None and not _matches_any(
                claim.numeric_value, leaves, numeric_tolerance
            ):
                raise ValueError("AI numeric claim does not match cited evidence")
            for number in extract_claim_numbers(claim.text):
                if not _matches_any(number, leaves, numeric_tolerance):
                    raise ValueError("AI claim number does not match cited evidence")

    @staticmethod
    def _numeric_value_is_grounded(
        value: float, evidence_ids: list[str], evidence_by_id: dict, tolerance: float
    ) -> bool:
        leaves: list[float] = []
        for evidence_id in evidence_ids:
            leaves.extend(_numeric_leaves(evidence_by_id[evidence_id].payload))
        return _matches_any(value, leaves, tolerance)

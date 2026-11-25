"""Grounded incident investigation service.

Builds an evidence package for one incident, lets an investigator query
bounded read-only tools (package views + database tools, at most a fixed
number of calls), validates the response against the (possibly extended)
package, persists a privacy-safe audit record, and returns either the
validated response or an explicit abstention. Validation failures never
reach the caller as if they were findings.
"""

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Protocol

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from blockpulse.domain.models import (
    AIClaim,
    AIInteractionAudit,
    AIInvestigationResponse,
    AnomalyScore,
    EvidencePackage,
    HealthStatus,
    Incident,
    IncidentStatus,
)
from blockpulse.infrastructure.database.repositories import (
    AIInteractionAuditRepository,
    AnomalyRepository,
    FeatureRepository,
    IncidentRepository,
    KlineQualityRepository,
)
from blockpulse.shared.time import ensure_utc

if TYPE_CHECKING:
    from blockpulse.infrastructure.config.settings import Settings

from .ai_validation import AIResponseValidator, AIValidationMetricsSink
from .evidence import EvidencePackageBuilder
from .investigation_tools import DbInvestigationTools, ToolExecution
from .tools import ToolRequest, ToolResult, package_tool_registry

MAX_TOOL_CALLS = 4
ExecuteTool = Callable[[ToolRequest], Awaitable[ToolResult]]


@dataclass
class InvestigationContext:
    """Mutable investigation state shared with the investigator."""

    incident: Incident
    anomaly: AnomalyScore
    package: EvidencePackage


class Investigator(Protocol):
    """A bounded investigation strategy driven through read-only tools."""

    name: str
    version: str

    async def investigate(
        self, context: InvestigationContext, execute_tool: ExecuteTool
    ) -> AIInvestigationResponse:
        """Produce a structured response using at most MAX_TOOL_CALLS tools."""
        ...


def _abstention(incident_id: str, reason: str) -> AIInvestigationResponse:
    return AIInvestigationResponse(
        incident_id=incident_id,
        summary="Investigation abstained.",
        claims=[],
        possible_explanations=[],
        confidence=0.0,
        unknowns=[reason],
        grounded=False,
    )


class TemplateInvestigator:
    """Deterministic investigator: fixed tool plan, factual claims only.

    Works offline with no model provider, which makes it the CI/demo
    default. Numbers are rendered with ``str(float)`` so extracted claim
    numbers round-trip exactly to the payload values they cite.
    """

    name = "template_investigator"
    version = "template-v1"

    async def investigate(
        self, context: InvestigationContext, execute_tool: ExecuteTool
    ) -> AIInvestigationResponse:
        incident = context.incident
        anomaly = context.anomaly
        package = context.package

        await execute_tool(ToolRequest(tool_name="incident.summary", arguments={}))
        detector_result = await execute_tool(
            ToolRequest(tool_name="detector.evidence", arguments={})
        )
        claims: list[AIClaim] = []
        if detector_result.evidence_ids:
            claims.append(
                AIClaim(
                    text=(
                        f"The {anomaly.detector_name} detector scored {anomaly.score} "
                        f"with drivers {', '.join(anomaly.drivers)}"
                    ),
                    evidence_ids=list(detector_result.evidence_ids),
                    numeric_value=anomaly.score,
                )
            )

        features_result = await execute_tool(
            ToolRequest(tool_name="features.latest", arguments={})
        )
        features_data = features_result.data.get("features", {})
        numeric_features = {
            name: value
            for name, value in features_data.items()
            if isinstance(value, (int, float))
        }
        if numeric_features and features_result.evidence_ids:
            top_name, top_value = max(numeric_features.items(), key=lambda kv: abs(kv[1]))
            claims.append(
                AIClaim(
                    text=f"The largest feature deviation was {top_name} at {top_value}",
                    evidence_ids=list(features_result.evidence_ids),
                    numeric_value=float(top_value),
                )
            )

        parts = anomaly.entity_id.split(":")
        if len(parts) == 2:
            symbol, interval = parts
            window_result = await execute_tool(
                ToolRequest(
                    tool_name="market.window_summary",
                    arguments={
                        "symbol": symbol,
                        "interval": interval,
                        "start": (
                            ensure_utc(anomaly.detected_at) - timedelta(hours=48)
                        ).isoformat(),
                        "end": (
                            ensure_utc(anomaly.detected_at) + timedelta(hours=48)
                        ).isoformat(),
                    },
                )
            )
            window_data = window_result.data
            if window_result.evidence_ids and window_data.get("candles", 0) > 0:
                claims.append(
                    AIClaim(
                        text=(
                            f"The surrounding window over {window_data['candles']} "
                            f"candles returned a fraction of {window_data['return_fraction']}"
                        ),
                        evidence_ids=list(window_result.evidence_ids),
                        numeric_value=float(window_data["return_fraction"]),
                    )
                )

        unknowns = list(package.unknowns)
        unknowns.extend(f"Quality warning: {warning}" for warning in package.quality_warnings)
        confidence = 0.5 if package.quality_warnings else 0.7
        return AIInvestigationResponse(
            incident_id=incident.incident_id,
            summary=(
                f"Investigation of {incident.incident_id}: {anomaly.detector_name} "
                f"score {anomaly.score} with drivers {', '.join(anomaly.drivers)}."
            ),
            claims=claims,
            possible_explanations=[],
            confidence=confidence,
            unknowns=unknowns,
            grounded=False,
        )


class IncidentInvestigationService:
    """Load evidence, run a bounded investigator, validate, and audit."""

    def __init__(
        self,
        investigator: Investigator | None = None,
        validator: AIResponseValidator | None = None,
        *,
        metrics: AIValidationMetricsSink | None = None,
    ) -> None:
        self.investigator: Investigator = investigator or TemplateInvestigator()
        self.validator = validator or AIResponseValidator()
        self.metrics = metrics

    async def investigate(
        self,
        session: AsyncSession,
        incident_id: str,
        *,
        now: datetime | None = None,
    ) -> AIInvestigationResponse:
        """Investigate one incident; returns a validated response or abstention."""

        started = time.perf_counter()
        checked_at = ensure_utc(now) if now is not None else datetime.now(UTC)
        incident_row = await IncidentRepository(session).get(incident_id)
        if incident_row is None:
            raise LookupError("incident not found")
        incident = Incident(
            incident_id=incident_row.incident_id,
            chain_id=incident_row.chain_id,
            created_at=ensure_utc(incident_row.created_at),
            status=IncidentStatus(incident_row.status),
            severity=HealthStatus(incident_row.severity),
            title=incident_row.title,
            anomaly_event_id=incident_row.anomaly_event_id,
            anomaly_score_id=incident_row.anomaly_score_id,
            evidence_ids=list(incident_row.evidence_ids),
            fingerprint=incident_row.fingerprint,
        )

        anomaly = None
        if incident.anomaly_score_id:
            anomaly = await AnomalyRepository(session).get(incident.anomaly_score_id)
        if anomaly is None and incident.anomaly_event_id:
            anomaly = await AnomalyRepository(session).get(incident.anomaly_event_id)
        if anomaly is None:
            response = _abstention(incident_id, "No anomaly score is stored for this incident.")
            await self._audit(session, incident_id, response, [], "abstained", checked_at, started)
            return response

        detected_at = ensure_utc(anomaly.detected_at)
        features = await FeatureRepository(session).fetch_range(
            anomaly.entity_id, detected_at - timedelta(days=7), detected_at + timedelta(seconds=1)
        )
        at_detection = [f for f in features if ensure_utc(f.measured_at) == detected_at]
        warnings: list[str] = []
        parts = anomaly.entity_id.split(":")
        if len(parts) == 2:
            quality_rows = await KlineQualityRepository(session).recent(parts[0], parts[1], limit=1)
            if quality_rows:
                warnings.extend(quality_rows[0].issues)
        package = EvidencePackageBuilder().build(
            incident,
            anomaly,
            at_detection,
            generated_at=checked_at,
            quality_warnings=warnings,
        )

        tools = DbInvestigationTools(session, package, incident, anomaly)
        tool_names: list[str] = []
        current_package = package

        async def execute_tool(request: ToolRequest) -> ToolResult:
            nonlocal current_package
            if len(tool_names) >= MAX_TOOL_CALLS:
                raise ValueError(f"tool call budget exceeded ({MAX_TOOL_CALLS})")
            if request.tool_name.startswith("incident."):
                result = package_tool_registry(current_package).execute(request)
                execution = ToolExecution(result=result, evidence=[])
            else:
                execution = await tools.execute(request)
            tool_names.append(request.tool_name)
            if execution.evidence:
                known = {item.evidence_id for item in current_package.evidence}
                merged = [
                    item for item in execution.evidence if item.evidence_id not in known
                ]
                if merged:
                    current_package = current_package.model_copy(
                        update={"evidence": [*current_package.evidence, *merged]}
                    )
            return execution.result

        context = InvestigationContext(
            incident=incident, anomaly=anomaly, package=current_package
        )
        try:
            response = await self.investigator.investigate(context, execute_tool)
        except Exception:
            response = _abstention(
                incident_id, "Investigator failed to produce a valid response."
            )
            await self._audit(
                session, incident_id, response, tool_names, "abstained", checked_at, started
            )
            return response
        # The package may have grown during tool execution; validate against it.
        context.package = current_package
        try:
            validated = self.validator.validate(
                response, current_package, metrics=self.metrics
            )
            state = "accepted"
        except ValueError:
            validated = _abstention(
                incident_id, "Automated response failed grounding validation."
            )
            state = "abstained"
        await self._audit(session, incident_id, validated, tool_names, state, checked_at, started)
        return validated

    async def _audit(
        self,
        session: AsyncSession,
        incident_id: str,
        response: AIInvestigationResponse,
        tool_names: list[str],
        state: str,
        checked_at: datetime,
        started: float,
    ) -> None:
        latency_ms = (time.perf_counter() - started) * 1000
        prompt_hash = sha256(
            f"{incident_id}|{self.investigator.name}|{','.join(tool_names)}|{response.summary}".encode()
        ).hexdigest()
        await AIInteractionAuditRepository(session).add(
            AIInteractionAudit(
                interaction_id=sha256(
                    f"{incident_id}|{prompt_hash}|{checked_at.isoformat()}".encode()
                ).hexdigest()[:40],
                incident_id=incident_id,
                model_version=getattr(self.investigator, "version", "unknown"),
                prompt_hash=prompt_hash,
                tool_calls=list(tool_names),
                latency_ms=latency_ms,
                validation_state=state,
                created_at=checked_at,
            )
        )


_SYSTEM_PROMPT = """You investigate one market-data incident using only the tools
and evidence provided.
Reply with ONE JSON object per step, either:
- {"tool_call": {"tool_name": "<tool>", "arguments": {...}}}
- or a final response with incident_id, summary, claims (text,
  evidence_ids, numeric_value), possible_explanations, confidence, unknowns
Allowed tools: incident.summary {}, incident.evidence {"evidence_id": "..."},
market.window_summary {"symbol","interval","start","end"},
market.candles {"symbol","interval","start","end","limit"},
features.latest {}, detector.evidence {}, quality.status {"symbol","interval"}.
Rules: every claim must cite evidence_ids from the package or tool results;
every number in claim text must exactly match a number in the cited
payloads; never assert a root cause or malicious intent; if evidence is
insufficient, reply with claims=[] and unknowns explaining why."""


class LlmInvestigator:
    """OpenAI-compatible chat investigator with a bounded tool loop.

    The model may request read-only tools one at a time (validated and
    executed by our code); its final structured response is validated by
    the caller against the evidence package before anything is shown.
    """

    name = "llm_investigator"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = "https://api.openai.com/v1",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 30.0,
        max_tool_calls: int = MAX_TOOL_CALLS,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.version = model
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self.timeout_seconds = timeout_seconds
        self.max_tool_calls = max_tool_calls

    async def investigate(
        self, context: InvestigationContext, execute_tool: ExecuteTool
    ) -> AIInvestigationResponse:
        incident = context.incident
        anomaly = context.anomaly
        user_payload = {
            "incident_id": incident.incident_id,
            "title": incident.title,
            "severity": incident.severity.value,
            "anomaly": anomaly.model_dump(mode="json"),
            "evidence": [
                {
                    "evidence_id": item.evidence_id,
                    "evidence_type": item.evidence_type,
                    "summary": item.summary,
                    "payload": item.payload,
                }
                for item in context.package.evidence
            ],
            "quality_warnings": context.package.quality_warnings,
        }
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(user_payload)},
        ]
        client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout_seconds,
            transport=self._transport,
            headers={"Authorization": f"Bearer {self.api_key}"},
        )
        try:
            tool_calls_made = 0
            for _step in range(self.max_tool_calls + 1):
                parsed = await self._chat_json(client, messages)
                if parsed is None:
                    return _abstention(
                        incident.incident_id, "Model returned invalid structured output."
                    )
                tool_call = parsed.get("tool_call")
                if tool_call is not None and tool_calls_made >= self.max_tool_calls:
                    return _abstention(
                        incident.incident_id, "Tool budget exhausted without a final response."
                    )
                if tool_call is None:
                    try:
                        return AIInvestigationResponse.model_validate(parsed)
                    except Exception:
                        return _abstention(
                            incident.incident_id, "Model response failed schema validation."
                        )
                try:
                    request = ToolRequest.model_validate(tool_call)
                    result = await execute_tool(request)
                    tool_calls_made += 1
                    observation: dict[str, Any] = {
                        "tool_result": result.model_dump(mode="json"),
                    }
                except Exception as exc:
                    observation = {"tool_error": f"{type(exc).__name__}: {exc}"}
                messages.append({"role": "user", "content": json.dumps(observation)})
            return _abstention(
                incident.incident_id, "Tool budget exhausted without a final response."
            )
        finally:
            await client.aclose()

    async def _chat_json(
        self, client: httpx.AsyncClient, messages: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        response = await client.post(
            "/chat/completions",
            json={
                "model": self.model,
                "messages": messages,
                "response_format": {"type": "json_object"},
            },
        )
        response.raise_for_status()
        payload = response.json()
        content = payload["choices"][0]["message"]["content"]
        try:
            parsed = json.loads(content)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None


def build_investigator(settings: "Settings") -> Investigator:
    """Select the LLM investigator when configured, else the template."""

    if settings.ai_api_key and settings.ai_model:
        return LlmInvestigator(
            api_key=settings.ai_api_key,
            model=settings.ai_model,
            base_url=settings.ai_base_url,
        )
    return TemplateInvestigator()

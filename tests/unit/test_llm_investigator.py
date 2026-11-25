import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx

from blockpulse.domain.models import (
    AnomalyScore,
    EvidencePackage,
    HealthStatus,
    Incident,
    IncidentStatus,
)
from blockpulse.incidents.application.investigation import (
    InvestigationContext,
    LlmInvestigator,
    TemplateInvestigator,
    build_investigator,
)
from blockpulse.incidents.application.tools import ToolRequest, ToolResult

NOW = datetime(2026, 11, 18, 12, tzinfo=UTC)


def _context() -> InvestigationContext:
    anomaly = AnomalyScore(
        anomaly_id="score-1",
        detector_name="robust_mad",
        detector_version="mad-v1",
        entity_type="market",
        entity_id="ETHUSDT:1h",
        chain_id=0,
        detected_at=NOW,
        score=0.9,
        severity=HealthStatus.WARNING,
        drivers=["volume_z_168"],
        feature_ids=["feat-1"],
    )
    incident = Incident(
        incident_id="inc-1",
        chain_id=0,
        created_at=NOW,
        status=IncidentStatus.OPEN,
        severity=HealthStatus.WARNING,
        title="market anomaly on ETHUSDT:1h",
        anomaly_event_id="score-1",
        anomaly_score_id="score-1",
    )
    return InvestigationContext(
        incident=incident,
        anomaly=anomaly,
        package=EvidencePackage(
            package_id="pkg-1", incident_id="inc-1", generated_at=NOW, evidence=[]
        ),
    )


def _client(handler, **kwargs):
    return LlmInvestigator(
        api_key="test-key",
        model="test-model",
        base_url="https://llm.example/v1",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def test_llm_investigator_runs_bounded_tool_loop() -> None:
    async def scenario() -> None:
        calls = {"llm": 0, "tools": []}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["llm"] += 1
            assert request.headers["Authorization"] == "Bearer test-key"
            if calls["llm"] == 1:
                body = {
                    "tool_call": {
                        "tool_name": "market.candles",
                        "arguments": {
                            "symbol": "ETHUSDT",
                            "interval": "1h",
                            "start": NOW.isoformat(),
                            "end": NOW.isoformat(),
                            "limit": 2,
                        },
                    }
                }
            else:
                body = {
                    "incident_id": "inc-1",
                    "summary": "Window examined.",
                    "claims": [
                        {
                            "text": "2 candles were returned",
                            "evidence_ids": ["ev-window-1"],
                            "numeric_value": 2,
                        }
                    ],
                    "possible_explanations": [],
                    "confidence": 0.7,
                    "unknowns": ["Root cause is not established."],
                }
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(body)}}]}
            )

        async def fake_execute(request: ToolRequest) -> ToolResult:
            calls["tools"].append(request.tool_name)
            return ToolResult(
                tool_name=request.tool_name,
                data={"candles": 2},
                evidence_ids=["ev-window-1"],
            )

        investigator = _client(handler)
        response = await investigator.investigate(_context(), fake_execute)
        assert calls["llm"] == 2
        assert calls["tools"] == ["market.candles"]
        assert response.claims[0].evidence_ids == ["ev-window-1"]
        assert response.incident_id == "inc-1"

    asyncio.run(scenario())


def test_llm_investigator_abstains_on_invalid_json() -> None:
    async def scenario() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "not json at all"}}]}
            )

        async def fake_execute(request: ToolRequest) -> ToolResult:
            raise AssertionError("tool must not be called")

        response = await _client(handler).investigate(_context(), fake_execute)
        assert response.claims == []
        assert response.unknowns

    asyncio.run(scenario())


def test_llm_investigator_respects_tool_budget() -> None:
    async def scenario() -> None:
        tool_calls = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            body = {"tool_call": {"tool_name": "detector.evidence", "arguments": {}}}
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(body)}}]}
            )

        async def fake_execute(request: ToolRequest) -> ToolResult:
            tool_calls["count"] += 1
            return ToolResult(tool_name=request.tool_name, data={}, evidence_ids=[])

        investigator = _client(handler, max_tool_calls=2)
        response = await investigator.investigate(_context(), fake_execute)
        assert tool_calls["count"] == 2
        assert response.claims == []
        assert "Tool budget exhausted" in response.unknowns[0]

    asyncio.run(scenario())


def test_build_investigator_selects_provider_or_template() -> None:
    template_settings = SimpleNamespace(ai_api_key=None, ai_model="", ai_base_url="https://x")
    assert isinstance(build_investigator(template_settings), TemplateInvestigator)
    llm_settings = SimpleNamespace(
        ai_api_key="k", ai_model="m1", ai_base_url="https://llm.example/v1"
    )
    investigator = build_investigator(llm_settings)
    assert isinstance(investigator, LlmInvestigator)
    assert investigator.version == "m1"

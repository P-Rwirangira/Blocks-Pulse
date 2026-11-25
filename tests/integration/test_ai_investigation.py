import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from blockpulse.domain.models import AnomalyScore, BinanceKline, HealthStatus
from blockpulse.incidents.application.evidence import EvidencePackageBuilder
from blockpulse.incidents.application.investigation_tools import DbInvestigationTools
from blockpulse.incidents.application.service import IncidentService
from blockpulse.incidents.application.tools import ToolRequest
from blockpulse.infrastructure.database.repositories import (
    AnomalyRepository,
    BinanceKlineRepository,
    Database,
    IncidentRepository,
    KlineQualityRepository,
)
from blockpulse.market_data.application.quality import KlineQualityReport
from blockpulse.market_data.application.service import CandleFeatureService

START = datetime(2026, 11, 18, tzinfo=UTC)
DETECTED = START + timedelta(hours=29)


def _candles(count: int = 30) -> list[BinanceKline]:
    candles = []
    for index in range(count):
        open_time = START + timedelta(hours=index)
        close = 100.0 + index
        candles.append(
            BinanceKline(
                symbol="ETHUSDT",
                interval="1h",
                open_time=open_time,
                close_time=open_time + timedelta(hours=1) - timedelta(milliseconds=1),
                open_price=close,
                high_price=close + 1,
                low_price=close - 1,
                close_price=close,
                volume=100.0 + index,
                quote_volume=(100.0 + index) * close,
                trade_count=50,
                taker_buy_volume=50.0,
                taker_buy_quote_volume=50.0 * close,
                collected_at=open_time + timedelta(hours=1),
                raw_payload=[index],
            )
        )
    return candles


async def _seed(session):
    end = START + timedelta(hours=30)
    await BinanceKlineRepository(session).upsert_many(_candles())
    built = await CandleFeatureService().build_and_store(
        session, "ETHUSDT", "1h", start=START, end=end, now=end
    )
    at_detection = [f for f in built.features if f.measured_at == DETECTED]
    spike_feature = next(f for f in at_detection if f.feature_name == "volume_ratio_24")
    score = AnomalyScore(
        anomaly_id="score-ai-1",
        detector_name="robust_mad",
        detector_version="mad-v1",
        entity_type="market",
        entity_id="ETHUSDT:1h",
        chain_id=0,
        detected_at=DETECTED,
        score=0.92,
        severity=HealthStatus.CRITICAL,
        drivers=["volume_ratio_24"],
        feature_ids=[spike_feature.feature_id],
        p_value=0.004,
    )
    await AnomalyRepository(session).add_many([score])
    incident = IncidentService().open_from_score(score)
    await IncidentRepository(session).add(incident)
    package = EvidencePackageBuilder().build(
        incident, score, at_detection, generated_at=end
    )
    return incident, score, package, spike_feature


def test_window_summary_and_candles_tools() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                incident, score, package, _ = await _seed(session)
                tools = DbInvestigationTools(session, package, incident, score)
                summary = await tools.execute(
                    ToolRequest(
                        tool_name="market.window_summary",
                        arguments={
                            "symbol": "ethusdt",
                            "interval": "1h",
                            "start": START.isoformat(),
                            "end": (START + timedelta(hours=10)).isoformat(),
                        },
                    )
                )
                assert summary.result.data["candles"] == 10
                assert summary.result.data["return_fraction"] == pytest.approx(0.09)
                assert summary.evidence[0].payload["candles"] == 10

                candles = await tools.execute(
                    ToolRequest(
                        tool_name="market.candles",
                        arguments={
                            "symbol": "ETHUSDT",
                            "interval": "1h",
                            "start": START.isoformat(),
                            "end": (START + timedelta(hours=10)).isoformat(),
                            "limit": 2,
                        },
                    )
                )
                assert len(candles.result.data["candles"]) == 2
        finally:
            await database.close()

    asyncio.run(scenario())


def test_tool_argument_validation() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                incident, score, package, _ = await _seed(session)
                tools = DbInvestigationTools(session, package, incident, score)
                with pytest.raises(ValueError):
                    await tools.execute(
                        ToolRequest(
                            tool_name="market.candles",
                            arguments={
                                "symbol": "ETHUSDT",
                                "interval": "1h",
                                "start": START.isoformat(),
                                "end": (START + timedelta(hours=1)).isoformat(),
                                "limit": 9999,
                            },
                        )
                    )
                with pytest.raises(ValueError):
                    await tools.execute(
                        ToolRequest(
                            tool_name="market.window_summary",
                            arguments={
                                "symbol": "ETHUSDT",
                                "interval": "1h",
                                "start": START.isoformat(),
                                "end": (START + timedelta(days=400)).isoformat(),
                            },
                        )
                    )
                with pytest.raises(ValueError):
                    await tools.execute(
                        ToolRequest(tool_name="market.drop_table", arguments={})
                    )
                with pytest.raises(ValueError):
                    await tools.execute(
                        ToolRequest(
                            tool_name="detector.evidence", arguments={"sql": "DROP TABLE x"}
                        )
                    )
        finally:
            await database.close()

    asyncio.run(scenario())


def test_features_detector_and_quality_tools() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                incident, score, package, spike_feature = await _seed(session)
                report = KlineQualityReport(
                    symbol="ETHUSDT",
                    interval="1h",
                    # After the seed's own valid report so recent(limit=1) finds this one.
                    checked_at=DETECTED + timedelta(hours=2),
                    expected_count=30,
                    present_count=29,
                    missing_count=1,
                    gap_count=1,
                    stale=False,
                    invalid_ohlc_count=0,
                    issues=("missing_candles",),
                    missing_open_times=(START + timedelta(hours=3),),
                )
                await KlineQualityRepository(session).add(report)
                tools = DbInvestigationTools(session, package, incident, score)

                features = await tools.execute(
                    ToolRequest(tool_name="features.latest", arguments={})
                )
                assert features.result.data["features"]["volume_ratio_24"] == pytest.approx(
                    spike_feature.value
                )

                detector = await tools.execute(
                    ToolRequest(tool_name="detector.evidence", arguments={})
                )
                assert detector.result.data["detector_name"] == "robust_mad"
                assert detector.result.data["p_value"] == pytest.approx(0.004)
                assert detector.result.evidence_ids == [
                    item.evidence_id
                    for item in package.evidence
                    if item.source_id == score.anomaly_id
                ]

                quality = await tools.execute(
                    ToolRequest(
                        tool_name="quality.status",
                        arguments={"symbol": "ETHUSDT", "interval": "1h"},
                    )
                )
                assert quality.result.data["valid"] is False
                assert quality.result.data["missing_count"] == 1

                fetched = await AnomalyRepository(session).get(score.anomaly_id)
                assert fetched is not None and fetched.p_value == pytest.approx(0.004)
        finally:
            await database.close()

    asyncio.run(scenario())


def test_template_investigation_is_grounded_and_audited() -> None:
    from blockpulse.incidents.application.investigation import IncidentInvestigationService
    from blockpulse.infrastructure.database.repositories import AIInteractionAuditRepository

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                incident, score, _package, _feature = await _seed(session)
                service = IncidentInvestigationService()
                response = await service.investigate(
                    session, incident.incident_id, now=DETECTED + timedelta(hours=2)
                )
                assert response.grounded is True
                assert len(response.claims) >= 2
                assert all(claim.evidence_ids for claim in response.claims)
                assert response.unknowns  # root-cause unknown always disclosed

                audits = await AIInteractionAuditRepository(session).recent(
                    incident.incident_id
                )
                assert len(audits) == 1
                assert audits[0].validation_state == "accepted"
                assert "market.window_summary" in audits[0].tool_calls
                assert audits[0].prompt_hash  # hash only; no prompt content stored
        finally:
            await database.close()

    asyncio.run(scenario())


def test_investigation_missing_incident_and_missing_score() -> None:
    from blockpulse.domain.models import HealthStatus, Incident, IncidentStatus
    from blockpulse.incidents.application.investigation import IncidentInvestigationService

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                service = IncidentInvestigationService()
                with pytest.raises(LookupError):
                    await service.investigate(session, "inc-missing", now=DETECTED)

                orphan = Incident(
                    incident_id="inc-orphan",
                    chain_id=0,
                    created_at=DETECTED,
                    status=IncidentStatus.OPEN,
                    severity=HealthStatus.WARNING,
                    title="market anomaly on ETHUSDT:1h",
                    anomaly_event_id="evt-without-score",
                )
                await IncidentRepository(session).add(orphan)
                response = await service.investigate(
                    session, "inc-orphan", now=DETECTED + timedelta(hours=1)
                )
                assert response.claims == []
                assert response.grounded is False
                assert response.unknowns
        finally:
            await database.close()

    asyncio.run(scenario())


def _seeded_database() -> tuple[Database, str]:
    database = Database("sqlite+aiosqlite:///:memory:")

    async def seed() -> str:
        await database.create_schema()
        async with database.sessions() as session:
            incident, _score, _package, _feature = await _seed(session)
            return incident.incident_id

    incident_id = asyncio.run(seed())
    return database, incident_id


def test_investigate_endpoint_returns_grounded_response() -> None:
    from fastapi.testclient import TestClient

    from blockpulse.interfaces.http.app import create_app

    database, incident_id = _seeded_database()
    try:
        client = TestClient(create_app(database))
        response = client.post(f"/api/v1/incidents/{incident_id}/investigate")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["grounded"] is True
        assert body["claims"]
        assert all(claim["evidence_ids"] for claim in body["claims"])
    finally:
        asyncio.run(database.close())


def test_investigate_endpoint_missing_incident_404() -> None:
    from fastapi.testclient import TestClient

    from blockpulse.infrastructure.config.settings import get_settings
    from blockpulse.interfaces.http.app import create_app

    get_settings.cache_clear()
    database, _incident_id = _seeded_database()
    try:
        client = TestClient(create_app(database))
        response = client.post("/api/v1/incidents/inc-nope/investigate")
        assert response.status_code == 404
    finally:
        asyncio.run(database.close())
        get_settings.cache_clear()


def test_investigate_endpoint_requires_api_key_when_configured(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from blockpulse.infrastructure.config.settings import get_settings
    from blockpulse.interfaces.http.app import create_app

    monkeypatch.setenv("BLOCKPULSE_INVESTIGATION_API_KEY", "secret123")
    get_settings.cache_clear()
    database, incident_id = _seeded_database()
    try:
        client = TestClient(create_app(database))
        assert client.post(f"/api/v1/incidents/{incident_id}/investigate").status_code == 401
        wrong = client.post(
            f"/api/v1/incidents/{incident_id}/investigate", headers={"X-API-Key": "nope"}
        )
        assert wrong.status_code == 401
        right = client.post(
            f"/api/v1/incidents/{incident_id}/investigate",
            headers={"X-API-Key": "secret123"},
        )
        assert right.status_code == 200, right.text
    finally:
        asyncio.run(database.close())
        get_settings.cache_clear()

import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import IntegrityError

from blockpulse.domain.models import AnomalyScore, HealthStatus, Incident, IncidentStatus
from blockpulse.infrastructure.database.repositories import (
    AnomalyRepository,
    Database,
    DetectionCursorRepository,
    IncidentRepository,
)


def _score(anomaly_id: str = "score-1", p_value: float | None = 0.004) -> AnomalyScore:
    return AnomalyScore(
        anomaly_id=anomaly_id,
        detector_name="isolation_forest",
        detector_version="iforest-v1",
        entity_type="market",
        entity_id="ETHUSDT:1h",
        chain_id=0,
        detected_at=datetime(2026, 11, 18, 12, tzinfo=UTC),
        score=0.996,
        severity=HealthStatus.WARNING,
        drivers=["volume_z_168"],
        feature_ids=["feature-1"],
        p_value=p_value,
    )


def _incident(incident_id: str, fingerprint: str) -> Incident:
    return Incident(
        incident_id=incident_id,
        chain_id=0,
        created_at=datetime(2026, 11, 18, 12, tzinfo=UTC),
        status=IncidentStatus.OPEN,
        severity=HealthStatus.WARNING,
        title="market anomaly on ETHUSDT:1h",
        anomaly_event_id="event-1",
        fingerprint=fingerprint,
    )


def test_anomaly_p_value_round_trips() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                repository = AnomalyRepository(session)
                assert await repository.add_many([_score()]) == 1
                rows = await repository.recent("ETHUSDT:1h")
                assert rows[0].p_value == pytest.approx(0.004)
        finally:
            await database.close()

    asyncio.run(scenario())


def test_detection_cursor_is_monotonic() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        now = datetime(2026, 11, 18, 12, tzinfo=UTC)
        try:
            async with database.sessions() as session:
                repository = DetectionCursorRepository(session)
                assert await repository.get("ETHUSDT", "1h") is None
                await repository.advance(
                    "ETHUSDT", "1h", datetime(2026, 11, 18, 10, tzinfo=UTC), updated_at=now
                )
                current = await repository.advance(
                    "ETHUSDT", "1h", datetime(2026, 11, 18, 9, tzinfo=UTC), updated_at=now
                )
                assert current == datetime(2026, 11, 18, 10, tzinfo=UTC)
        finally:
            await database.close()

    asyncio.run(scenario())


def test_active_fingerprint_lookup_and_uniqueness() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                repository = IncidentRepository(session)
                assert await repository.add(_incident("inc-1", "fp-1")) is True
                active = await repository.get_active_by_fingerprint("fp-1")
                assert active is not None and active.incident_id == "inc-1"

                # A second active incident with the same fingerprint violates
                # the partial unique index at flush/commit time.
                with pytest.raises(IntegrityError):
                    await repository.add(_incident("inc-2", "fp-1"))
                await session.rollback()

                # Terminal incidents no longer match the active lookup.
                row = await repository.get("inc-1")
                assert row is not None
                row.status = "resolved"
                await session.commit()
                assert await repository.get_active_by_fingerprint("fp-1") is None
        finally:
            await database.close()

    asyncio.run(scenario())

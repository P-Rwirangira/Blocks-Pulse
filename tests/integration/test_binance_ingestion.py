import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from blockpulse.domain.models import QuarantinedKline
from blockpulse.infrastructure.database.repositories import (
    CollectionCursorRepository,
    Database,
    QuarantinedKlineRepository,
    QuarantinedKlineRow,
)


def test_collection_cursor_is_monotonic_and_utc_safe() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        now = datetime(2026, 11, 18, 12, tzinfo=UTC)
        try:
            async with database.sessions() as session:
                repository = CollectionCursorRepository(session)
                assert await repository.get("ETHUSDT", "1h") is None

                first = await repository.advance(
                    "ETHUSDT", "1h", datetime(2026, 11, 18, 10, tzinfo=UTC), updated_at=now
                )
                assert first == datetime(2026, 11, 18, 10, tzinfo=UTC)

                # A stale/late advance must never move the watermark backward,
                # and SQLite's naive round-trip must come back as UTC-aware.
                second = await repository.advance(
                    "ETHUSDT", "1h", datetime(2026, 11, 18, 9, tzinfo=UTC), updated_at=now
                )
                assert second == datetime(2026, 11, 18, 10, tzinfo=UTC)
                assert second.tzinfo is not None

                third = await repository.advance(
                    "ETHUSDT", "1h", datetime(2026, 11, 18, 11), updated_at=now
                )
                assert third == datetime(2026, 11, 18, 11, tzinfo=UTC)
                assert await repository.get("ETHUSDT", "1h") == third
                assert await repository.get("BTCUSDT", "1h") is None
        finally:
            await database.close()

    asyncio.run(scenario())


def test_quarantined_klines_are_idempotent() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        received_at = datetime(2026, 11, 18, 12, tzinfo=UTC)
        item = QuarantinedKline(
            symbol="ETHUSDT",
            interval="1h",
            reason="invalid_ohlc",
            raw_payload=[1_700_000_000_000, "2000.0", "1900.0"],
            received_at=received_at,
        )
        try:
            async with database.sessions() as session:
                repository = QuarantinedKlineRepository(session)
                assert await repository.add_many([item, item]) == 1
                assert await repository.add_many([item]) == 0

                count = await session.scalar(select(func.count()).select_from(QuarantinedKlineRow))
                assert count == 1
                row = await session.scalar(select(QuarantinedKlineRow))
                assert row is not None
                assert row.reason == "invalid_ohlc"
                assert row.received_at.replace(tzinfo=UTC) == received_at
        finally:
            await database.close()

    asyncio.run(scenario())


def test_quarantine_reason_changes_identity() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        base = QuarantinedKline(
            symbol="ETHUSDT",
            interval="1h",
            reason="invalid_ohlc",
            raw_payload=[1],
            received_at=datetime(2026, 11, 18, 12, tzinfo=UTC),
        )
        other = base.model_copy(
            update={
                "reason": "invalid_number",
                "received_at": base.received_at + timedelta(seconds=1),
            }
        )
        try:
            async with database.sessions() as session:
                repository = QuarantinedKlineRepository(session)
                assert await repository.add_many([base]) == 1
                assert await repository.add_many([other]) == 1
        finally:
            await database.close()

    asyncio.run(scenario())

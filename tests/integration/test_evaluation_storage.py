import asyncio
from datetime import UTC, datetime

from blockpulse.domain.models import DatasetManifest
from blockpulse.infrastructure.database.repositories import (
    Database,
    DatasetManifestRepository,
)


def _manifest(manifest_id: str = "manifest-1") -> DatasetManifest:
    return DatasetManifest(
        manifest_id=manifest_id,
        symbol="ETHUSDT",
        interval="1h",
        start_time=datetime(2023, 11, 18, tzinfo=UTC),
        end_time=datetime(2026, 12, 16, tzinfo=UTC),
        row_count=27_000,
        content_hash="a" * 64,
        fetched_at=datetime(2026, 12, 16, 12, tzinfo=UTC),
    )


def test_dataset_manifests_are_idempotent() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                repository = DatasetManifestRepository(session)
                assert await repository.add(_manifest()) is True
                assert await repository.add(_manifest()) is False
                rows = await repository.recent("ETHUSDT", "1h")
                assert len(rows) == 1
                assert rows[0].content_hash == "a" * 64
                fetched = await repository.get("manifest-1")
                assert fetched is not None and fetched.row_count == 27_000
        finally:
            await database.close()

    asyncio.run(scenario())

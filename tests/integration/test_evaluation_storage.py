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


def test_drift_reports_are_idempotent() -> None:
    from datetime import timedelta

    from blockpulse.infrastructure.database.repositories import DriftReportRepository
    from blockpulse.market_data.application.drift import FeatureDriftReport

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        start = datetime(2026, 11, 18, tzinfo=UTC)
        report = FeatureDriftReport(
            entity_id="ETHUSDT:1h",
            feature_name="volume_z_168",
            reference_start=start,
            reference_end=start + timedelta(days=30),
            current_start=start + timedelta(days=31),
            current_end=start + timedelta(days=61),
            psi=0.42,
            level="significant",
            computed_at=start + timedelta(days=62),
        )
        try:
            async with database.sessions() as session:
                repository = DriftReportRepository(session)
                assert await repository.add(report) is True
                assert await repository.add(report) is False
                rows = await repository.recent("ETHUSDT:1h")
                assert len(rows) == 1
                assert rows[0].level == "significant"
        finally:
            await database.close()

    asyncio.run(scenario())

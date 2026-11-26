import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from blockpulse.domain.models import BinanceKline, DatasetManifest
from blockpulse.infrastructure.database.repositories import (
    BinanceKlineRepository,
    Database,
    DatasetManifestRepository,
    DriftReportRepository,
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


def _seed_candles(count: int = 1300) -> list[BinanceKline]:
    start = datetime(2026, 11, 18, tzinfo=UTC)
    candles = []
    for index in range(count):
        open_time = start + timedelta(hours=index)
        close = 100.0 * (1.0005**index)
        volume = 100.0 + (index % 7)
        candles.append(
            BinanceKline(
                symbol="ETHUSDT",
                interval="1h",
                open_time=open_time,
                close_time=open_time + timedelta(hours=1) - timedelta(milliseconds=1),
                open_price=close * 0.999,
                high_price=close * 1.002,
                low_price=close * 0.998,
                close_price=close,
                volume=volume,
                quote_volume=volume * close,
                trade_count=50,
                taker_buy_volume=volume * 0.55,
                taker_buy_quote_volume=volume * close * 0.55,
                collected_at=open_time + timedelta(hours=1),
                raw_payload=[index],
            )
        )
    return candles


def test_evaluate_cli_records_manifest_and_drift(monkeypatch, tmp_path) -> None:
    from blockpulse.infrastructure.config.settings import get_settings
    from blockpulse.interfaces.cli import binance_evaluate as evaluate_module
    from blockpulse.market_data.application.service import CandleFeatureService

    url = f"sqlite+aiosqlite:///{tmp_path / 'eval.db'}"
    monkeypatch.setenv("BLOCKPULSE_DATABASE_URL", url)
    monkeypatch.setenv("BLOCKPULSE_DETECTOR_TRAIN_CANDLES", "300")
    monkeypatch.setenv("BLOCKPULSE_DETECTOR_CALIBRATION_CANDLES", "100")
    get_settings.cache_clear()
    start = datetime(2026, 11, 18, tzinfo=UTC)
    end = start + timedelta(hours=1300)

    async def seed() -> None:
        database = Database(url)
        await database.create_schema()
        try:
            async with database.sessions() as session:
                await BinanceKlineRepository(session).upsert_many(_seed_candles())
                await CandleFeatureService().build_and_store(
                    session, "ETHUSDT", "1h", start=start, end=end, now=end
                )
        finally:
            await database.close()

    try:
        asyncio.run(seed())
        code = asyncio.run(
            evaluate_module.run(["ETHUSDT"], "1h", start, end, alpha=0.05, now=end)
        )
        assert code == 0

        async def verify() -> None:
            database = Database(url)
            try:
                async with database.sessions() as session:
                    manifests = await DatasetManifestRepository(session).recent(
                        "ETHUSDT", "1h"
                    )
                    assert len(manifests) == 1
                    assert manifests[0].row_count == 1300
                    drift = await DriftReportRepository(session).recent("ETHUSDT:1h")
                    assert drift  # one row per feature present in both windows
            finally:
                await database.close()

        asyncio.run(verify())
    finally:
        get_settings.cache_clear()


def test_evaluate_cli_writes_results_file(monkeypatch, tmp_path) -> None:
    from blockpulse.infrastructure.config.settings import get_settings
    from blockpulse.interfaces.cli import binance_evaluate as evaluate_module
    from blockpulse.market_data.application.service import CandleFeatureService

    url = f"sqlite+aiosqlite:///{tmp_path / 'eval_out.db'}"
    monkeypatch.setenv("BLOCKPULSE_DATABASE_URL", url)
    monkeypatch.setenv("BLOCKPULSE_DETECTOR_TRAIN_CANDLES", "300")
    monkeypatch.setenv("BLOCKPULSE_DETECTOR_CALIBRATION_CANDLES", "100")
    get_settings.cache_clear()
    start = datetime(2026, 11, 18, tzinfo=UTC)
    end = start + timedelta(hours=1300)
    output = tmp_path / "RESULTS.md"

    async def seed() -> None:
        database = Database(url)
        await database.create_schema()
        try:
            async with database.sessions() as session:
                await BinanceKlineRepository(session).upsert_many(_seed_candles())
                await CandleFeatureService().build_and_store(
                    session, "ETHUSDT", "1h", start=start, end=end, now=end
                )
        finally:
            await database.close()

    try:
        asyncio.run(seed())
        code = asyncio.run(
            evaluate_module.run(
                ["ETHUSDT"], "1h", start, end, alpha=0.05, output_path=str(output), now=end
            )
        )
        assert code == 0
        text = output.read_text(encoding="utf-8")
        assert "real data" in text
        assert "Walk-forward folds" in text
        assert "Known-event study" in text
    finally:
        get_settings.cache_clear()


def test_evaluate_main_parses_args(monkeypatch) -> None:
    from blockpulse.infrastructure.config.settings import get_settings
    from blockpulse.interfaces.cli import binance_evaluate as evaluate_module

    seen: dict = {}

    async def fake_run(
        symbols,
        interval,
        start_time,
        end_time,
        *,
        alpha=None,
        output_path=None,
        json_output=None,
        now=None,
    ):
        seen.update(
            symbols=symbols, alpha=alpha, output=output_path, start=start_time, end=end_time
        )
        return 0

    monkeypatch.setattr(evaluate_module, "run", fake_run)
    monkeypatch.setattr(
        "sys.argv",
        [
            "blockpulse-evaluate",
            "--symbol",
            "ethusdt",
            "--alpha",
            "0.025",
            "--output",
            "docs/RESULTS.md",
            "--start-date",
            "2026-01-01",
            "--end-date",
            "2026-01-02",
        ],
    )
    get_settings.cache_clear()
    try:
        with pytest.raises(SystemExit) as excinfo:
            evaluate_module.main()
        assert excinfo.value.code == 0
        assert seen["alpha"] == 0.025
        assert seen["output"] == "docs/RESULTS.md"
        assert seen["start"] == datetime(2026, 1, 1, tzinfo=UTC)
    finally:
        get_settings.cache_clear()


def test_evaluate_cli_writes_json_output(monkeypatch, tmp_path) -> None:
    import json as json_module

    from blockpulse.infrastructure.config.settings import get_settings
    from blockpulse.interfaces.cli import binance_evaluate as evaluate_module
    from blockpulse.market_data.application.service import CandleFeatureService

    url = f"sqlite+aiosqlite:///{tmp_path / 'eval_json.db'}"
    monkeypatch.setenv("BLOCKPULSE_DATABASE_URL", url)
    monkeypatch.setenv("BLOCKPULSE_DETECTOR_TRAIN_CANDLES", "300")
    monkeypatch.setenv("BLOCKPULSE_DETECTOR_CALIBRATION_CANDLES", "100")
    get_settings.cache_clear()
    start = datetime(2026, 11, 18, tzinfo=UTC)
    end = start + timedelta(hours=1300)
    output = tmp_path / "evaluation.json"

    async def seed() -> None:
        database = Database(url)
        await database.create_schema()
        try:
            async with database.sessions() as session:
                await BinanceKlineRepository(session).upsert_many(_seed_candles())
                await CandleFeatureService().build_and_store(
                    session, "ETHUSDT", "1h", start=start, end=end, now=end
                )
        finally:
            await database.close()

    try:
        asyncio.run(seed())
        code = asyncio.run(
            evaluate_module.run(
                ["ETHUSDT"], "1h", start, end,
                alpha=0.05, json_output=str(output), now=end,
            )
        )
        assert code == 0
        payload = json_module.loads(output.read_text(encoding="utf-8"))
        symbol_data = payload["symbols"]["ETHUSDT"]
        assert symbol_data["row_count"] == 1300
        assert symbol_data["folds"]
        assert symbol_data["chosen_alpha"] == 0.05
    finally:
        get_settings.cache_clear()

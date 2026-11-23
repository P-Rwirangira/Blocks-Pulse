import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from blockpulse.domain.models import (
    AnomalyScore,
    BinanceKline,
    HealthStatus,
    Incident,
    IncidentStatus,
)
from blockpulse.infrastructure.database.repositories import (
    AnomalyRepository,
    BinanceKlineRepository,
    Database,
    DetectionCursorRepository,
    IncidentRepository,
)
from blockpulse.market_data.application.service import (
    CandleDetectionService,
    CandleFeatureService,
)

START = datetime(2026, 11, 18, tzinfo=UTC)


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


def _candle_series(count: int = 260, *, skip: int | None = None, spike: bool = False):
    candles = []
    for index in range(count):
        if index == skip:
            continue
        open_time = START + timedelta(hours=index)
        close = 100.0 * (1.0005**index)
        volume = 10000.0 if spike and index == count - 1 else 100.0 + (index % 7)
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


async def _seed_with_features(session, candles) -> datetime:
    end = START + timedelta(hours=260)
    await BinanceKlineRepository(session).upsert_many(candles)
    await CandleFeatureService().build_and_store(
        session, "ETHUSDT", "1h", start=START, end=end, now=end
    )
    return end


def test_detection_creates_incident_once_for_volume_spike() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        spike_open = START + timedelta(hours=259)
        try:
            async with database.sessions() as session:
                end = await _seed_with_features(session, _candle_series(spike=True))
                service = CandleDetectionService(alpha=0.05, calibration_candles=20)
                result = await service.detect_and_store(
                    session, "ETHUSDT", "1h", start=spike_open, end=end, now=end
                )
                # Calibrated p-value is recorded; the extreme univariate
                # breach (critical L2) creates the incident even though a
                # single-feature spike need not rank extreme in 12-D IF.
                assert spike_open in result.p_values
                assert result.scores_written > 0
                assert result.incidents_created == 1

                incidents = await IncidentRepository(session).recent(chain_id=0)
                assert len(incidents) == 1
                assert "anomaly" in incidents[0].title
                evidence = await IncidentRepository(session).evidence(incidents[0].incident_id)
                assert evidence  # anomaly + feature evidence persisted

                rerun = await service.detect_and_store(
                    session, "ETHUSDT", "1h", start=spike_open, end=end, now=end
                )
                assert rerun.incidents_created == 0
        finally:
            await database.close()

    asyncio.run(scenario())


def test_detection_clean_series_creates_no_incident() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        last_open = START + timedelta(hours=259)
        try:
            async with database.sessions() as session:
                end = await _seed_with_features(session, _candle_series())
                result = await CandleDetectionService(
                    alpha=0.05, calibration_candles=20
                ).detect_and_store(
                    session, "ETHUSDT", "1h", start=last_open, end=end, now=end
                )
                assert result.incidents_created == 0
                assert result.quality.valid
        finally:
            await database.close()

    asyncio.run(scenario())


def test_detection_gap_creates_quality_incident() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        window_start = START + timedelta(hours=90)
        try:
            async with database.sessions() as session:
                end = await _seed_with_features(session, _candle_series(skip=100))
                result = await CandleDetectionService(
                    alpha=0.05, calibration_candles=20
                ).detect_and_store(
                    session, "ETHUSDT", "1h", start=window_start, end=end, now=end
                )
                assert result.quality.missing_count == 1
                incidents = await IncidentRepository(session).recent(chain_id=0)
                quality = [i for i in incidents if i.title.startswith("Data quality")]
                assert len(quality) == 1
                evidence = await IncidentRepository(session).evidence(quality[0].incident_id)
                assert evidence and evidence[0].evidence_type == "kline_quality_report"
        finally:
            await database.close()

    asyncio.run(scenario())


def test_detector_cli_run_creates_incident(monkeypatch, tmp_path) -> None:
    from blockpulse.infrastructure.config.settings import get_settings
    from blockpulse.interfaces.cli import binance_detector as detector_module

    url = f"sqlite+aiosqlite:///{tmp_path / 'detect.db'}"
    monkeypatch.setenv("BLOCKPULSE_DATABASE_URL", url)
    get_settings.cache_clear()
    spike_open = START + timedelta(hours=259)
    end = START + timedelta(hours=260)

    async def seed() -> None:
        database = Database(url)
        await database.create_schema()
        try:
            async with database.sessions() as session:
                await _seed_with_features(session, _candle_series(spike=True))
        finally:
            await database.close()

    try:
        asyncio.run(seed())
        code = asyncio.run(
            detector_module.run(["ETHUSDT"], "1h", spike_open, end, alpha=0.05, now=end)
        )
        assert code == 0

        async def verify() -> None:
            database = Database(url)
            try:
                async with database.sessions() as session:
                    incidents = await IncidentRepository(session).recent(chain_id=0)
                    assert len(incidents) == 1
            finally:
                await database.close()

        asyncio.run(verify())
    finally:
        get_settings.cache_clear()


def test_detector_loop_processes_from_collection_watermark(monkeypatch) -> None:
    from blockpulse.infrastructure.config.settings import get_settings
    from blockpulse.infrastructure.database.repositories import CollectionCursorRepository
    from blockpulse.interfaces.cli import binance_detector as detector_module

    get_settings.cache_clear()

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        candle = _candle_series(11)[10]
        try:
            async with database.sessions() as session:
                service = CandleDetectionService()
                # No collection watermark yet: nothing to process.
                assert await detector_module._process_new_candles(
                    session, "ETHUSDT", "1h", START + timedelta(hours=11), service
                ) is None

                await BinanceKlineRepository(session).upsert_many([candle])
                await CollectionCursorRepository(session).advance(
                    "ETHUSDT", "1h", candle.open_time, updated_at=candle.open_time
                )
                result = await detector_module._process_new_candles(
                    session, "ETHUSDT", "1h", START + timedelta(hours=11), service
                )
                assert result is not None and result.candles_seen == 1

                # Detection cursor now at the watermark: nothing new.
                assert await detector_module._process_new_candles(
                    session, "ETHUSDT", "1h", START + timedelta(hours=11), service
                ) is None
        finally:
            await database.close()

    try:
        asyncio.run(scenario())
    finally:
        get_settings.cache_clear()


def test_detector_forever_cycles_until_interrupted(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    from blockpulse.infrastructure.config.settings import get_settings
    from blockpulse.interfaces.cli import binance_detector as detector_module

    monkeypatch.setenv("BLOCKPULSE_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'loop.db'}")
    monkeypatch.setenv("BLOCKPULSE_BINANCE_SYMBOLS_JSON", '["ETHUSDT"]')
    get_settings.cache_clear()
    outcomes: list = [
        SimpleNamespace(candles_seen=3, scores_written=2, incidents_created=1),
        RuntimeError("boom"),
        KeyboardInterrupt(),
    ]
    calls = {"count": 0}

    async def fake_process(session, symbol, interval, now, service):
        outcome = outcomes[min(calls["count"], len(outcomes) - 1)]
        calls["count"] += 1
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def fake_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(detector_module, "_process_new_candles", fake_process)
    monkeypatch.setattr(detector_module, "start_http_server", lambda *a, **k: None)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    try:
        with pytest.raises(KeyboardInterrupt):
            asyncio.run(detector_module.run_forever())
        assert calls["count"] == 3
    finally:
        get_settings.cache_clear()


def test_detector_entry_points(monkeypatch) -> None:
    from blockpulse.infrastructure.config.settings import get_settings
    from blockpulse.interfaces.cli import binance_detector as detector_module

    seen: dict = {}

    async def fake_run(symbols, interval, start_time, end_time, *, alpha=None, now=None):
        seen.update(symbols=symbols, alpha=alpha, start=start_time, end=end_time)
        return 0

    async def fake_forever() -> None:
        return None

    monkeypatch.setattr(detector_module, "run", fake_run)
    monkeypatch.setattr(detector_module, "run_forever", fake_forever)
    monkeypatch.setattr(
        "sys.argv",
        [
            "blockpulse-detect",
            "--symbol",
            "ethusdt",
            "--alpha",
            "0.05",
            "--start-date",
            "2026-01-01",
            "--end-date",
            "2026-01-02",
        ],
    )
    get_settings.cache_clear()
    try:
        with pytest.raises(SystemExit) as excinfo:
            detector_module.main()
        assert excinfo.value.code == 0
        assert seen["alpha"] == 0.05
        assert seen["start"] == datetime(2026, 1, 1, tzinfo=UTC)
        with pytest.raises(SystemExit) as excinfo:
            detector_module.worker_main()
        assert excinfo.value.code in (0, None)
    finally:
        get_settings.cache_clear()

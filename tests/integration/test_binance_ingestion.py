import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from blockpulse.domain.models import BinanceKline, QuarantinedKline
from blockpulse.infrastructure.config.settings import get_settings
from blockpulse.infrastructure.database.repositories import (
    BinanceKlineRepository,
    CollectionCursorRepository,
    Database,
    QuarantinedKlineRepository,
    QuarantinedKlineRow,
)
from blockpulse.interfaces.cli.binance_backfill import backfill_symbol
from blockpulse.interfaces.cli.binance_collector import collect_once
from blockpulse.market_data.adapters.binance.spot import KlinePage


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


def _kline(
    open_time: datetime,
    *,
    collected_at: datetime,
    close_price: float = 2050.0,
    volume: float = 12.5,
) -> BinanceKline:
    return BinanceKline(
        symbol="ETHUSDT",
        interval="1h",
        open_time=open_time,
        close_time=open_time + timedelta(hours=1) - timedelta(milliseconds=1),
        open_price=2000.0,
        high_price=2100.0,
        low_price=1900.0,
        close_price=close_price,
        volume=volume,
        quote_volume=25000.0,
        trade_count=42,
        taker_buy_volume=6.2,
        taker_buy_quote_volume=12400.0,
        collected_at=collected_at,
        raw_payload=[int(open_time.timestamp() * 1000)],
    )


OPEN = datetime(2026, 11, 18, 0, tzinfo=UTC)
DURING = datetime(2026, 11, 18, 0, 30, tzinfo=UTC)
AFTER_CLOSE = datetime(2026, 11, 18, 1, 0, 5, tzinfo=UTC)


def test_upsert_inserts_then_refreshes_forming_candle() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                repository = BinanceKlineRepository(session)
                first = await repository.upsert_many([_kline(OPEN, collected_at=DURING)])
                assert (first.inserted, first.updated, first.skipped_final) == (1, 0, 0)

                refreshed = _kline(OPEN, collected_at=AFTER_CLOSE, close_price=2099.0, volume=99.0)
                second = await repository.upsert_many([refreshed])
                assert (second.inserted, second.updated, second.skipped_final) == (0, 1, 0)

                rows = await repository.recent("ETHUSDT", "1h", limit=10)
                assert len(rows) == 1
                assert rows[0].close_price == 2099.0
                assert rows[0].volume == 99.0
        finally:
            await database.close()

    asyncio.run(scenario())


def test_upsert_never_rewrites_final_candle() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                repository = BinanceKlineRepository(session)
                await repository.upsert_many([_kline(OPEN, collected_at=DURING)])
                await repository.upsert_many(
                    [_kline(OPEN, collected_at=AFTER_CLOSE, close_price=2099.0)]
                )

                late = _kline(
                    OPEN,
                    collected_at=datetime(2026, 11, 18, 2, tzinfo=UTC),
                    close_price=1500.0,
                    volume=1.0,
                )
                result = await repository.upsert_many([late])
                assert (result.inserted, result.updated, result.skipped_final) == (0, 0, 1)

                rows = await repository.recent("ETHUSDT", "1h", limit=10)
                assert rows[0].close_price == 2099.0
        finally:
            await database.close()

    asyncio.run(scenario())


def test_upsert_rejects_mixed_page_and_handles_empty() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                repository = BinanceKlineRepository(session)
                empty = await repository.upsert_many([])
                assert empty.written == 0
                other = _kline(OPEN, collected_at=DURING).model_copy(update={"symbol": "BTCUSDT"})
                try:
                    await repository.upsert_many([_kline(OPEN, collected_at=DURING), other])
                    raise AssertionError("mixed-symbol page must be rejected")
                except ValueError as exc:
                    assert "one symbol and interval" in str(exc)
        finally:
            await database.close()

    asyncio.run(scenario())


def test_concurrent_upserts_do_not_lose_the_batch(tmp_path) -> None:
    async def scenario() -> None:
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'race.db'}")
        await database.create_schema()
        try:
            async def write(close_price: float) -> None:
                async with database.sessions() as session:
                    await BinanceKlineRepository(session).upsert_many(
                        [_kline(OPEN, collected_at=DURING, close_price=close_price)]
                    )

            await asyncio.gather(write(2050.0), write(2060.0))
            async with database.sessions() as session:
                rows = await BinanceKlineRepository(session).recent("ETHUSDT", "1h", limit=10)
                assert len(rows) == 1
                assert rows[0].close_price in {2050.0, 2060.0}
        finally:
            await database.close()

    asyncio.run(scenario())


class _FakeSpotClient:
    """In-memory klines_page stand-in recording the requested start times."""

    def __init__(self, rows_by_symbol: dict[str, list[BinanceKline]]) -> None:
        self.rows_by_symbol = rows_by_symbol
        self.calls: list[tuple[str, datetime]] = []
        self.quarantined: list[QuarantinedKline] = []

    async def klines_page(
        self, symbol: str, interval: str, start: datetime, end: datetime, limit: int
    ) -> KlinePage:
        self.calls.append((symbol, start))
        accepted = [
            row
            for row in self.rows_by_symbol.get(symbol, [])
            if start <= row.open_time < end
        ][:limit]
        return KlinePage(accepted=accepted, quarantined=list(self.quarantined))

    async def aclose(self) -> None:
        pass


def _hour(day: int, hour: int) -> datetime:
    return datetime(2026, 11, day, hour, tzinfo=UTC)


def test_collector_resumes_from_watermark(monkeypatch) -> None:
    monkeypatch.setenv("BLOCKPULSE_BINANCE_SYMBOLS_JSON", '["ETHUSDT"]')
    get_settings.cache_clear()

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        rows = [
            _kline(_hour(18, h), collected_at=_hour(18, h + 1)) for h in (0, 1, 2)
        ]
        fake = _FakeSpotClient({"ETHUSDT": rows})
        try:
            written = await collect_once(
                database=database, client=fake, now=_hour(18, 3)
            )
            assert written == 3
            async with database.sessions() as session:
                watermark = await CollectionCursorRepository(session).get("ETHUSDT", "1h")
                assert watermark == _hour(18, 2)

            fake.rows_by_symbol["ETHUSDT"].append(
                _kline(_hour(18, 3), collected_at=_hour(18, 4))
            )
            written = await collect_once(
                database=database, client=fake, now=_hour(18, 4)
            )
            assert written == 1
            assert fake.calls[-1] == ("ETHUSDT", _hour(18, 3))
            async with database.sessions() as session:
                watermark = await CollectionCursorRepository(session).get("ETHUSDT", "1h")
                assert watermark == _hour(18, 3)
        finally:
            await database.close()

    try:
        asyncio.run(scenario())
    finally:
        get_settings.cache_clear()


def test_collector_bootstraps_from_latest_stored_candle(monkeypatch) -> None:
    monkeypatch.setenv("BLOCKPULSE_BINANCE_SYMBOLS_JSON", '["ETHUSDT"]')
    get_settings.cache_clear()

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                await BinanceKlineRepository(session).upsert_many(
                    [_kline(_hour(18, 10), collected_at=_hour(18, 11))]
                )
            fake = _FakeSpotClient(
                {"ETHUSDT": [_kline(_hour(18, 11), collected_at=_hour(18, 12))]}
            )
            written = await collect_once(
                database=database, client=fake, now=_hour(18, 12)
            )
            assert written == 1
            assert fake.calls[0] == ("ETHUSDT", _hour(18, 11))
        finally:
            await database.close()

    try:
        asyncio.run(scenario())
    finally:
        get_settings.cache_clear()


def test_backfill_fills_older_window_and_quarantines() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                kline_repository = BinanceKlineRepository(session)
                quarantine_repository = QuarantinedKlineRepository(session)
                await kline_repository.upsert_many(
                    [_kline(_hour(18, 10), collected_at=_hour(18, 11))]
                )
                fake = _FakeSpotClient(
                    {
                        "ETHUSDT": [
                            _kline(_hour(18, h), collected_at=_hour(18, h + 1))
                            for h in (0, 1, 2)
                        ]
                    }
                )
                fake.quarantined = [
                    QuarantinedKline(
                        symbol="ETHUSDT",
                        interval="1h",
                        reason="invalid_ohlc",
                        raw_payload=[1, 2],
                        received_at=_hour(18, 3),
                    )
                ]
                pages, inserted = await backfill_symbol(
                    fake,
                    kline_repository,
                    "ETHUSDT",
                    "1h",
                    _hour(18, 0),
                    _hour(18, 3),
                    10,
                    quarantine_repository,
                )
                assert pages == 1
                assert inserted == 3
                rows = await kline_repository.recent("ETHUSDT", "1h", limit=10)
                assert len(rows) == 4
                count = await session.scalar(
                    select(func.count()).select_from(QuarantinedKlineRow)
                )
                assert count == 1
        finally:
            await database.close()

    asyncio.run(scenario())


class _FailingSpotClient(_FakeSpotClient):
    def __init__(self, rows_by_symbol, fail_symbols=()) -> None:
        super().__init__(rows_by_symbol)
        self.fail_symbols = set(fail_symbols)
        self.closed = False

    async def klines_page(
        self, symbol: str, interval: str, start: datetime, end: datetime, limit: int
    ) -> KlinePage:
        if symbol in self.fail_symbols:
            raise RuntimeError("exchange unavailable")
        return await super().klines_page(symbol, interval, start, end, limit)

    async def aclose(self) -> None:
        self.closed = True


def test_collector_paginates_and_reports_metrics(monkeypatch) -> None:
    from blockpulse.infrastructure.observability import MetricsRegistry

    monkeypatch.setenv("BLOCKPULSE_BINANCE_SYMBOLS_JSON", '["ETHUSDT"]')
    monkeypatch.setenv("BLOCKPULSE_BINANCE_KLINE_LIMIT", "2")
    get_settings.cache_clear()

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        fake = _FakeSpotClient(
            {"ETHUSDT": [_kline(_hour(18, h), collected_at=_hour(18, h + 1)) for h in (0, 1, 2)]}
        )
        fake.quarantined = [
            QuarantinedKline(
                symbol="ETHUSDT",
                interval="1h",
                reason="invalid_ohlc",
                raw_payload=[9],
                received_at=_hour(18, 3),
            )
        ]
        metrics = MetricsRegistry()
        try:
            written = await collect_once(metrics, database=database, client=fake, now=_hour(18, 3))
            assert written == 3
            assert len(fake.calls) == 2
            rendered = metrics.render().decode()
            assert "blockpulse_binance_quarantined_total" in rendered
            assert "blockpulse_binance_freshness_lag_seconds" in rendered
            assert "blockpulse_binance_klines_total" in rendered
        finally:
            await database.close()

    try:
        asyncio.run(scenario())
    finally:
        get_settings.cache_clear()


def test_collector_isolates_symbol_failures(monkeypatch) -> None:
    monkeypatch.setenv("BLOCKPULSE_BINANCE_SYMBOLS_JSON", '["ETHUSDT","BTCUSDT"]')
    get_settings.cache_clear()

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        fake = _FailingSpotClient(
            {
                "ETHUSDT": [_kline(_hour(18, 0), collected_at=_hour(18, 1))],
                "BTCUSDT": [],
            },
            fail_symbols={"BTCUSDT"},
        )
        try:
            with pytest.raises(RuntimeError, match="failed for 1 symbol"):
                await collect_once(database=database, client=fake, now=_hour(18, 3))
            async with database.sessions() as session:
                rows = await BinanceKlineRepository(session).recent("ETHUSDT", "1h", limit=10)
                assert len(rows) == 1
        finally:
            await database.close()

    try:
        asyncio.run(scenario())
    finally:
        get_settings.cache_clear()


def test_collector_rejects_empty_symbol_config(monkeypatch) -> None:
    monkeypatch.setenv("BLOCKPULSE_BINANCE_SYMBOLS_JSON", "[]")
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="at least one Binance symbol"):
            asyncio.run(collect_once())
    finally:
        get_settings.cache_clear()


def test_collect_once_closes_owned_resources(monkeypatch) -> None:
    from blockpulse.interfaces.cli import binance_collector as collector_module

    monkeypatch.setenv("BLOCKPULSE_BINANCE_SYMBOLS_JSON", '["ETHUSDT"]')
    get_settings.cache_clear()

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        fake = _FailingSpotClient(
            {"ETHUSDT": [_kline(_hour(18, 0), collected_at=_hour(18, 1))]}
        )
        monkeypatch.setattr(collector_module, "BinanceSpotClient", lambda *a, **k: fake)
        monkeypatch.setattr(collector_module, "Database", lambda url: database)
        written = await collect_once(now=_hour(18, 3))
        assert written == 1
        assert fake.closed is True  # owned client closed in collect_once's finally

    try:
        asyncio.run(scenario())
    finally:
        get_settings.cache_clear()


def test_collect_forever_cycles_until_interrupted(monkeypatch, tmp_path) -> None:
    from blockpulse.interfaces.cli import binance_collector as collector_module

    monkeypatch.setenv(
        "BLOCKPULSE_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'loop.db'}"
    )
    get_settings.cache_clear()
    outcomes: list = [7, RuntimeError("boom"), KeyboardInterrupt()]
    calls = {"count": 0}

    async def fake_collect_once(metrics=None, **kwargs):
        outcome = outcomes[min(calls["count"], len(outcomes) - 1)]
        calls["count"] += 1
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def fake_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(collector_module, "collect_once", fake_collect_once)
    monkeypatch.setattr(collector_module, "start_http_server", lambda *a, **k: None)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    try:
        with pytest.raises(KeyboardInterrupt):
            asyncio.run(collector_module.collect_forever())
        assert calls["count"] == 3
    finally:
        get_settings.cache_clear()


def test_collector_entry_points_exit_cleanly(monkeypatch) -> None:
    from blockpulse.interfaces.cli import binance_collector as collector_module

    async def fake_once(*args, **kwargs) -> int:
        return 0

    async def fake_forever() -> None:
        return None

    monkeypatch.setattr(collector_module, "collect_once", fake_once)
    monkeypatch.setattr(collector_module, "collect_forever", fake_forever)
    with pytest.raises(SystemExit) as excinfo:
        collector_module.main()
    assert excinfo.value.code == 0
    with pytest.raises(SystemExit) as excinfo:
        collector_module.worker_main()
    assert excinfo.value.code in (0, None)


def test_backfill_run_uses_fake_client(monkeypatch, tmp_path) -> None:
    from blockpulse.interfaces.cli import binance_backfill as backfill_module

    monkeypatch.setenv(
        "BLOCKPULSE_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'backfill.db'}"
    )
    get_settings.cache_clear()
    fake = _FailingSpotClient(
        {
            "ETHUSDT": [
                _kline(_hour(18, 0), collected_at=_hour(18, 1)),
                _kline(_hour(18, 1), collected_at=_hour(18, 2)),
            ]
        }
    )
    monkeypatch.setattr(backfill_module, "BinanceSpotClient", lambda *a, **k: fake)
    try:
        code = asyncio.run(
            backfill_module.run(["ETHUSDT"], "1h", _hour(18, 0), _hour(18, 2))
        )
        assert code == 0
        assert fake.closed is True
    finally:
        get_settings.cache_clear()


def test_backfill_main_parses_utc_date_window(monkeypatch) -> None:
    from blockpulse.interfaces.cli import binance_backfill as backfill_module

    seen: dict = {}

    async def fake_run(symbols, interval, start_time, end_time) -> int:
        seen.update(symbols=symbols, interval=interval, start=start_time, end=end_time)
        return 0

    monkeypatch.setattr(backfill_module, "run", fake_run)
    monkeypatch.setattr(
        "sys.argv",
        [
            "blockpulse-backfill-binance",
            "--symbol",
            "ethusdt",
            "--start-date",
            "2026-01-01",
            "--end-date",
            "2026-01-02",
        ],
    )
    get_settings.cache_clear()
    try:
        with pytest.raises(SystemExit) as excinfo:
            backfill_module.main()
        assert excinfo.value.code == 0
        assert seen["start"] == datetime(2026, 1, 1, tzinfo=UTC)
        assert seen["end"] == datetime(2026, 1, 3, tzinfo=UTC)
    finally:
        get_settings.cache_clear()


def test_kline_quality_reports_are_idempotent() -> None:
    from blockpulse.market_data.application.quality import KlineQualityReport

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        report = KlineQualityReport(
            symbol="ETHUSDT",
            interval="1h",
            checked_at=_hour(18, 5),
            expected_count=5,
            present_count=4,
            missing_count=1,
            gap_count=1,
            stale=False,
            invalid_ohlc_count=0,
            issues=("missing_candles",),
            missing_open_times=(_hour(18, 2),),
        )
        try:
            async with database.sessions() as session:
                from blockpulse.infrastructure.database.repositories import (
                    KlineQualityRepository,
                )

                repository = KlineQualityRepository(session)
                assert await repository.add(report) is True
                assert await repository.add(report) is False
                rows = await repository.recent("ETHUSDT", "1h")
                assert len(rows) == 1
                assert rows[0].issues == ["missing_candles"]
                assert rows[0].missing_count == 1
        finally:
            await database.close()

    asyncio.run(scenario())


def test_fetch_range_returns_ascending_utc_candles() -> None:
    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        try:
            async with database.sessions() as session:
                repository = BinanceKlineRepository(session)
                candles = [
                    _kline(_hour(18, h), collected_at=_hour(18, h + 1)) for h in (0, 1, 2, 3)
                ]
                await repository.upsert_many(candles)
                fetched = await repository.fetch_range(
                    "ETHUSDT", "1h", _hour(18, 1), _hour(18, 3)
                )
                assert [candle.open_time for candle in fetched] == [_hour(18, 1), _hour(18, 2)]
                assert all(candle.open_time.tzinfo is not None for candle in fetched)
                assert fetched[0].close_price == 2050.0
        finally:
            await database.close()

    asyncio.run(scenario())


def _seed_series(count: int = 200, *, skip: int | None = None) -> list[BinanceKline]:
    candles = []
    for index in range(count):
        if index == skip:
            continue
        open_time = OPEN + timedelta(hours=index)
        candles.append(_kline(open_time, collected_at=open_time + timedelta(hours=1)))
    return candles


def test_candle_feature_service_persists_idempotently() -> None:
    from blockpulse.infrastructure.database.repositories import (
        FeatureRepository,
        KlineQualityRepository,
    )
    from blockpulse.market_data.application.service import CandleFeatureService

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        start = OPEN
        end = OPEN + timedelta(hours=200)
        now = end
        try:
            async with database.sessions() as session:
                await BinanceKlineRepository(session).upsert_many(_seed_series())
                service = CandleFeatureService()
                first = await service.build_and_store(
                    session, "ethusdt", "1h", start=start, end=end, now=now
                )
                assert first.candles_seen == 200
                assert first.features_written > 0
                assert first.report.valid

                second = await service.build_and_store(
                    session, "ETHUSDT", "1h", start=start, end=end, now=now
                )
                assert second.features_written == 0

                stored = await FeatureRepository(session).recent("ETHUSDT:1h", limit=5)
                assert len(stored) == 5
                reports = await KlineQualityRepository(session).recent("ETHUSDT", "1h")
                assert len(reports) == 1
        finally:
            await database.close()

    asyncio.run(scenario())


def test_candle_feature_service_marks_gap_windows_degraded() -> None:
    from blockpulse.market_data.application.service import CandleFeatureService

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        start = OPEN
        end = OPEN + timedelta(hours=200)
        try:
            async with database.sessions() as session:
                await BinanceKlineRepository(session).upsert_many(_seed_series(skip=100))
                result = await CandleFeatureService().build_and_store(
                    session, "ETHUSDT", "1h", start=start, end=end, now=end
                )
                assert result.candles_seen == 199
                assert result.report.missing_count == 1
                last_open = end - timedelta(hours=1)
                last_z = next(
                    f
                    for f in result.features
                    if f.feature_name == "volume_z_168" and f.measured_at == last_open
                )
                assert last_z.quality_status == "degraded"
        finally:
            await database.close()

    asyncio.run(scenario())


def test_candle_feature_service_quality_only_writes_no_features() -> None:
    from blockpulse.infrastructure.database.repositories import FeatureRepository
    from blockpulse.market_data.application.service import CandleFeatureService

    async def scenario() -> None:
        database = Database("sqlite+aiosqlite:///:memory:")
        await database.create_schema()
        start = OPEN
        end = OPEN + timedelta(hours=10)
        try:
            async with database.sessions() as session:
                await BinanceKlineRepository(session).upsert_many(_seed_series(10))
                report = await CandleFeatureService().assess_and_store(
                    session, "ETHUSDT", "1h", start=start, end=end, now=end
                )
                assert report.valid
                stored = await FeatureRepository(session).recent("ETHUSDT:1h", limit=5)
                assert stored == []
        finally:
            await database.close()

    asyncio.run(scenario())


def test_feature_cli_run_builds_features(monkeypatch, tmp_path) -> None:
    from blockpulse.infrastructure.database.repositories import FeatureRepository
    from blockpulse.interfaces.cli import binance_features as features_module

    url = f"sqlite+aiosqlite:///{tmp_path / 'features.db'}"
    monkeypatch.setenv("BLOCKPULSE_DATABASE_URL", url)
    get_settings.cache_clear()
    start = OPEN
    end = OPEN + timedelta(hours=200)

    async def seed() -> None:
        database = Database(url)
        await database.create_schema()
        try:
            async with database.sessions() as session:
                await BinanceKlineRepository(session).upsert_many(_seed_series())
        finally:
            await database.close()

    async def verify() -> None:
        database = Database(url)
        try:
            async with database.sessions() as session:
                stored = await FeatureRepository(session).recent("ETHUSDT:1h", limit=5)
                assert len(stored) == 5
        finally:
            await database.close()

    try:
        asyncio.run(seed())
        code = asyncio.run(
            features_module.run(["ETHUSDT"], "1h", start, end, now=end)
        )
        assert code == 0
        asyncio.run(verify())
    finally:
        get_settings.cache_clear()


def test_feature_cli_quality_only_stores_report_without_features(
    monkeypatch, tmp_path
) -> None:
    from blockpulse.infrastructure.database.repositories import (
        FeatureRepository,
        KlineQualityRepository,
    )
    from blockpulse.interfaces.cli import binance_features as features_module

    url = f"sqlite+aiosqlite:///{tmp_path / 'quality_only.db'}"
    monkeypatch.setenv("BLOCKPULSE_DATABASE_URL", url)
    get_settings.cache_clear()
    start = OPEN
    end = OPEN + timedelta(hours=10)

    async def seed() -> None:
        database = Database(url)
        await database.create_schema()
        try:
            async with database.sessions() as session:
                await BinanceKlineRepository(session).upsert_many(_seed_series(10))
        finally:
            await database.close()

    try:
        asyncio.run(seed())
        code = asyncio.run(
            features_module.run(
                ["ETHUSDT"], "1h", start, end, quality_only=True, now=end
            )
        )
        assert code == 0

        async def verify() -> None:
            database = Database(url)
            try:
                async with database.sessions() as session:
                    assert await FeatureRepository(session).recent("ETHUSDT:1h") == []
                    reports = await KlineQualityRepository(session).recent("ETHUSDT", "1h")
                    assert len(reports) == 1
            finally:
                await database.close()

        asyncio.run(verify())
    finally:
        get_settings.cache_clear()


def test_feature_cli_main_parses_quality_only(monkeypatch) -> None:
    from blockpulse.interfaces.cli import binance_features as features_module

    seen: dict = {}

    async def fake_run(symbols, interval, start_time, end_time, *, quality_only=False, now=None):
        seen.update(
            symbols=symbols,
            interval=interval,
            start=start_time,
            end=end_time,
            quality_only=quality_only,
        )
        return 0

    monkeypatch.setattr(features_module, "run", fake_run)
    monkeypatch.setattr(
        "sys.argv",
        [
            "blockpulse-build-features",
            "--symbol",
            "ethusdt",
            "--start-date",
            "2026-01-01",
            "--end-date",
            "2026-01-02",
            "--quality-only",
        ],
    )
    get_settings.cache_clear()
    try:
        with pytest.raises(SystemExit) as excinfo:
            features_module.main()
        assert excinfo.value.code == 0
        assert seen["quality_only"] is True
        assert seen["start"] == datetime(2026, 1, 1, tzinfo=UTC)
        assert seen["end"] == datetime(2026, 1, 3, tzinfo=UTC)
    finally:
        get_settings.cache_clear()


def test_feature_loop_cycles_until_interrupted(monkeypatch, tmp_path) -> None:
    from blockpulse.infrastructure.config.settings import get_settings
    from blockpulse.interfaces.cli import binance_features as features_module

    monkeypatch.setenv(
        "BLOCKPULSE_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'featloop.db'}"
    )
    monkeypatch.setenv("BLOCKPULSE_BINANCE_SYMBOLS_JSON", '["ETHUSDT"]')
    get_settings.cache_clear()
    outcomes: list = [0, RuntimeError("boom"), KeyboardInterrupt()]
    calls = {"count": 0, "windows": []}

    async def fake_run(symbols, interval, start, end, **kwargs):
        calls["count"] += 1
        calls["windows"].append(end - start)
        outcome = outcomes[min(calls["count"] - 1, len(outcomes) - 1)]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def fake_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(features_module, "run", fake_run)
    monkeypatch.setattr(features_module, "start_http_server", lambda *a, **k: None)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    try:
        with pytest.raises(KeyboardInterrupt):
            asyncio.run(features_module.run_forever())
        assert calls["count"] == 3
        assert calls["windows"] == [timedelta(days=2)] * 3

        async def fake_forever() -> None:
            return None

        monkeypatch.setattr(features_module, "run_forever", fake_forever)
        with pytest.raises(SystemExit) as excinfo:
            features_module.worker_main()
        assert excinfo.value.code in (0, None)
    finally:
        get_settings.cache_clear()

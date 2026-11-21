import asyncio
from datetime import UTC, datetime, timedelta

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

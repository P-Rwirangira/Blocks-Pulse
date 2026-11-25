"""Continuous Binance Spot kline collector.

Collection is incremental: each symbol/interval resumes from its stored
watermark (the last completely collected candle), so a cycle only fetches
candles newer than the watermark plus the still-forming candle. The
watermark is event time, never wall-clock time, so missing candles are
retried on the next cycle instead of being skipped.
"""

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta

from prometheus_client.exposition import start_http_server

from blockpulse.infrastructure.config.settings import get_settings
from blockpulse.infrastructure.database.repositories import (
    BinanceKlineRepository,
    CollectionCursorRepository,
    Database,
    QuarantinedKlineRepository,
)
from blockpulse.infrastructure.observability import MetricsRegistry
from blockpulse.market_data.adapters.binance.spot import BinanceSpotClient
from blockpulse.shared.time import candle_is_closed, interval_delta, next_open_time


def _configured_symbols() -> list[str]:
    settings = get_settings()
    symbols = json.loads(settings.binance_symbols_json)
    if (
        not isinstance(symbols, list)
        or not symbols
        or not all(isinstance(symbol, str) and symbol.strip() for symbol in symbols)
    ):
        raise RuntimeError("configure at least one Binance symbol")
    return symbols


async def collect_once(
    metrics: MetricsRegistry | None = None,
    *,
    database: Database | None = None,
    client: BinanceSpotClient | None = None,
    now: datetime | None = None,
) -> int:
    """Run one incremental collection cycle for every configured symbol."""

    settings = get_settings()
    symbols = _configured_symbols()
    interval = settings.binance_interval
    interval_delta(interval)  # validate interval notation before any I/O
    end = now or datetime.now(UTC)

    own_database = database is None
    db = database or Database(settings.database_url)
    await db.create_schema()
    own_client = client is None
    spot = client or BinanceSpotClient(
        str(settings.binance_base_url),
        settings.rpc_timeout_seconds,
        max_retries=settings.binance_max_retries,
    )
    semaphore = asyncio.Semaphore(settings.binance_max_concurrency)

    async def collect_symbol(symbol: str) -> int:
        normalized = symbol.upper()
        async with semaphore, db.sessions() as session:
            kline_repository = BinanceKlineRepository(session)
            cursor_repository = CollectionCursorRepository(session)
            quarantine_repository = QuarantinedKlineRepository(session)

            watermark = await cursor_repository.get(normalized, interval)
            if watermark is not None:
                start = next_open_time(watermark, interval)
            else:
                bootstrap = end - timedelta(days=settings.binance_bootstrap_lookback_days)
                latest = await kline_repository.latest_open_time(normalized, interval)
                start = (
                    bootstrap
                    if latest is None
                    else max(bootstrap, next_open_time(latest, interval))
                )

            pages = written = quarantined_total = 0
            while start < end and pages < settings.binance_max_pages_per_cycle:
                page = await spot.klines_page(
                    normalized, interval, start, end, settings.binance_kline_limit
                )
                pages += 1
                if page.quarantined:
                    quarantined_total += await quarantine_repository.add_many(page.quarantined)
                    if metrics is not None:
                        for item in page.quarantined:
                            metrics.observe_binance_quarantined(
                                normalized, interval, item.reason
                            )
                result = await kline_repository.upsert_many(page.accepted)
                written += result.written
                if metrics is not None and result.written:
                    metrics.observe_binance_klines(normalized, interval, result.written)

                closed = [
                    row.open_time
                    for row in page.accepted
                    if candle_is_closed(row.open_time, interval, end)
                ]
                if closed:
                    watermark = await cursor_repository.advance(
                        normalized, interval, max(closed), updated_at=end
                    )

                fetched = len(page.accepted) + len(page.quarantined)
                if fetched == 0 or fetched < settings.binance_kline_limit or not page.accepted:
                    break
                start = next_open_time(max(row.open_time for row in page.accepted), interval)

            if metrics is not None and watermark is not None:
                lag = (end - next_open_time(watermark, interval)).total_seconds()
                metrics.set_binance_freshness_lag(normalized, interval, lag)
            print(
                f"symbol={normalized} interval={interval} pages={pages} written={written} "
                f"quarantined={quarantined_total} "
                f"watermark={watermark.isoformat() if watermark else None}",
                flush=True,
            )
            return written

    try:
        results = await asyncio.gather(
            *(collect_symbol(symbol) for symbol in symbols), return_exceptions=True
        )
        total_written = 0
        failures: list[Exception] = []
        for symbol, result in zip(symbols, results, strict=True):
            if isinstance(result, Exception):
                failures.append(result)
                print(
                    f"symbol={str(symbol).upper()} failed={type(result).__name__}: {result}",
                    flush=True,
                )
            else:
                total_written += result
        if failures:
            raise RuntimeError(f"Binance collection failed for {len(failures)} symbol(s)")
        print(f"symbols={len(symbols)} interval={interval} written={total_written}", flush=True)
        return total_written
    finally:
        if own_client:
            await spot.aclose()
        if own_database:
            await db.close()


async def collect_forever() -> None:
    """Collect on an interval forever, keeping one engine and client alive."""

    settings = get_settings()
    metrics = MetricsRegistry()
    start_http_server(settings.metrics_port, registry=metrics.registry)
    database = Database(settings.database_url)
    await database.create_schema()
    client = BinanceSpotClient(
        str(settings.binance_base_url),
        settings.rpc_timeout_seconds,
        max_retries=settings.binance_max_retries,
    )
    try:
        while True:
            started = time.perf_counter()
            try:
                written = await collect_once(metrics, database=database, client=client)
                metrics.observe_collection(written, (time.perf_counter() - started) * 1000)
            except Exception as exc:  # keep the worker alive; next cycle retries the source
                metrics.observe_binance_failure()
                print(f"binance_collection_failed={type(exc).__name__}: {exc}", flush=True)
            await asyncio.sleep(settings.collection_interval_seconds)
    finally:
        await client.aclose()
        await database.close()


def main() -> None:
    raise SystemExit(asyncio.run(collect_once()))


def worker_main() -> None:
    raise SystemExit(asyncio.run(collect_forever()))

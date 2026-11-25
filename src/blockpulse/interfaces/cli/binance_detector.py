"""Binance candle anomaly detector worker.

One-shot mode scores an explicit UTC date window. Loop mode keys off the
Phase 1 collection watermark: each cycle processes candles newer than the
detection cursor up to the last collected candle, so detection trails
collection without rescanning history.
"""

import argparse
import asyncio
import json
from datetime import UTC, date, datetime, timedelta

from prometheus_client.exposition import start_http_server

from blockpulse.infrastructure.config.settings import get_settings
from blockpulse.infrastructure.database.repositories import (
    CollectionCursorRepository,
    Database,
    DetectionCursorRepository,
)
from blockpulse.infrastructure.observability import MetricsRegistry
from blockpulse.market_data.application.service import CandleDetectionService
from blockpulse.shared.time import interval_delta, next_open_time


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


def _service(metrics: MetricsRegistry | None = None, alpha: float | None = None):
    settings = get_settings()
    return CandleDetectionService(
        alpha=settings.detection_alpha if alpha is None else alpha,
        train_candles=settings.detector_train_candles,
        calibration_candles=settings.detector_calibration_candles,
        metrics=metrics,
    )


async def run(
    symbols: list[str],
    interval: str,
    start_time: datetime,
    end_time: datetime,
    *,
    alpha: float | None = None,
    now: datetime | None = None,
) -> int:
    """Score one explicit window for every symbol."""

    interval_delta(interval)
    database = Database(get_settings().database_url)
    await database.create_schema()
    service = _service(alpha=alpha)
    checked_at = now or datetime.now(UTC)
    try:
        async with database.sessions() as session:
            for symbol in symbols:
                normalized = symbol.upper()
                result = await service.detect_and_store(
                    session,
                    normalized,
                    interval,
                    start=start_time,
                    end=end_time,
                    now=checked_at,
                )
                print(
                    f"symbol={normalized} interval={interval} "
                    f"candles={result.candles_seen} scores_written={result.scores_written} "
                    f"incidents_created={result.incidents_created} "
                    f"incidents_deduplicated={result.incidents_deduplicated} "
                    f"quality_valid={result.quality.valid}",
                    flush=True,
                )
        return 0
    finally:
        await database.close()


async def _process_new_candles(session, symbol: str, interval: str, now: datetime, service):
    watermark = await CollectionCursorRepository(session).get(symbol, interval)
    if watermark is None:
        return None
    cursor = await DetectionCursorRepository(session).get(symbol, interval)
    start = watermark if cursor is None else next_open_time(cursor, interval)
    if start > watermark:
        return None
    return await service.detect_and_store(
        session,
        symbol,
        interval,
        start=start,
        end=watermark + interval_delta(interval),
        now=now,
    )


async def run_forever() -> None:
    """Poll collection watermarks and detect on newly collected candles."""

    settings = get_settings()
    metrics = MetricsRegistry()
    start_http_server(settings.metrics_port, registry=metrics.registry)
    database = Database(settings.database_url)
    await database.create_schema()
    service = _service(metrics=metrics)
    interval = settings.binance_interval
    try:
        while True:
            try:
                async with database.sessions() as session:
                    for symbol in _configured_symbols():
                        result = await _process_new_candles(
                            session, symbol.upper(), interval, datetime.now(UTC), service
                        )
                        if result is not None:
                            print(
                                f"symbol={symbol.upper()} interval={interval} "
                                f"candles={result.candles_seen} "
                                f"scores_written={result.scores_written} "
                                f"incidents_created={result.incidents_created}",
                                flush=True,
                            )
            except Exception as exc:  # keep the worker alive; next cycle retries
                print(f"detection_cycle_failed={type(exc).__name__}: {exc}", flush=True)
            await asyncio.sleep(settings.detection_poll_seconds)
    finally:
        await database.close()


def main() -> None:
    settings = get_settings()
    configured = json.loads(settings.binance_symbols_json)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", action="append", dest="symbols")
    parser.add_argument("--interval", default=settings.binance_interval)
    parser.add_argument("--start-date", default="2023-11-18")
    parser.add_argument("--end-date", default=date.today().isoformat())
    parser.add_argument("--alpha", type=float, default=None)
    args = parser.parse_args()
    symbols = args.symbols or configured
    if not symbols or not all(isinstance(symbol, str) and symbol.strip() for symbol in symbols):
        raise ValueError("configure at least one Binance symbol")
    start = datetime.combine(date.fromisoformat(args.start_date), datetime.min.time(), tzinfo=UTC)
    end = datetime.combine(
        date.fromisoformat(args.end_date) + timedelta(days=1), datetime.min.time(), tzinfo=UTC
    )
    raise SystemExit(asyncio.run(run(symbols, args.interval, start, end, alpha=args.alpha)))


def worker_main() -> None:
    raise SystemExit(asyncio.run(run_forever()))


if __name__ == "__main__":
    main()

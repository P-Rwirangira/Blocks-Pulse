"""Build Binance kline quality reports and candle-v1 features."""

import argparse
import asyncio
import json
from datetime import UTC, date, datetime, timedelta

from prometheus_client.exposition import start_http_server

from blockpulse.infrastructure.config.settings import get_settings
from blockpulse.infrastructure.database.repositories import Database
from blockpulse.infrastructure.observability import MetricsRegistry
from blockpulse.market_data.application.service import CandleFeatureService
from blockpulse.shared.time import interval_delta


def _configured_symbols() -> list[str]:
    symbols = json.loads(get_settings().binance_symbols_json)
    if (
        not isinstance(symbols, list)
        or not symbols
        or not all(isinstance(symbol, str) and symbol.strip() for symbol in symbols)
    ):
        raise RuntimeError("configure at least one Binance symbol")
    return symbols


async def run(
    symbols: list[str],
    interval: str,
    start_time: datetime,
    end_time: datetime,
    *,
    quality_only: bool = False,
    now: datetime | None = None,
    database: Database | None = None,
    metrics: MetricsRegistry | None = None,
) -> int:
    """Assess (and optionally feature-build) stored candles per symbol."""

    settings = get_settings()
    interval_delta(interval)  # fail fast on unsupported interval notation
    own_database = database is None
    db = database or Database(settings.database_url)
    await db.create_schema()
    metrics = metrics or MetricsRegistry()
    service = CandleFeatureService(metrics=metrics)
    checked_at = now or datetime.now(UTC)
    try:
        async with db.sessions() as session:
            for symbol in symbols:
                normalized = symbol.upper()
                if quality_only:
                    report = await service.assess_and_store(
                        session,
                        normalized,
                        interval,
                        start=start_time,
                        end=end_time,
                        now=checked_at,
                    )
                    print(
                        f"symbol={normalized} interval={interval} quality_only=True "
                        f"valid={report.valid} issues={','.join(report.issues) or 'none'}",
                        flush=True,
                    )
                else:
                    result = await service.build_and_store(
                        session,
                        normalized,
                        interval,
                        start=start_time,
                        end=end_time,
                        now=checked_at,
                    )
                    report = result.report
                    print(
                        f"symbol={normalized} interval={interval} "
                        f"candles={result.candles_seen} "
                        f"features_written={result.features_written} "
                        f"valid={report.valid} issues={','.join(report.issues) or 'none'}",
                        flush=True,
                    )
                metrics.set_data_quality(f"binance:{normalized}:{interval}", report.valid)
        return 0
    finally:
        if own_database:
            await db.close()


async def run_forever() -> None:
    """Periodically build features for a trailing window of stored candles.

    Each cycle covers ``feature_build_window_days`` ending now; the builder
    is idempotent, so overlapping windows only write newly closed candles.
    """

    settings = get_settings()
    metrics = MetricsRegistry()
    start_http_server(settings.metrics_port, registry=metrics.registry)
    database = Database(settings.database_url)
    await database.create_schema()
    interval = settings.binance_interval
    try:
        while True:
            try:
                checked_at = datetime.now(UTC)
                start = checked_at - timedelta(days=settings.feature_build_window_days)
                await run(
                    _configured_symbols(),
                    interval,
                    start,
                    checked_at,
                    now=checked_at,
                    database=database,
                    metrics=metrics,
                )
            except Exception as exc:  # keep the worker alive; next cycle retries
                print(f"feature_build_cycle_failed={type(exc).__name__}: {exc}", flush=True)
            await asyncio.sleep(settings.feature_build_interval_seconds)
    finally:
        await database.close()


def worker_main() -> None:
    raise SystemExit(asyncio.run(run_forever()))


def main() -> None:
    settings = get_settings()
    configured = json.loads(settings.binance_symbols_json)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", action="append", dest="symbols")
    parser.add_argument("--interval", default=settings.binance_interval)
    parser.add_argument("--start-date", default="2023-11-18")
    parser.add_argument("--end-date", default=date.today().isoformat())
    parser.add_argument("--quality-only", action="store_true")
    args = parser.parse_args()
    symbols = args.symbols or configured
    if not symbols or not all(isinstance(symbol, str) and symbol.strip() for symbol in symbols):
        raise ValueError("configure at least one Binance symbol")
    start = datetime.combine(date.fromisoformat(args.start_date), datetime.min.time(), tzinfo=UTC)
    end = datetime.combine(
        date.fromisoformat(args.end_date) + timedelta(days=1), datetime.min.time(), tzinfo=UTC
    )
    raise SystemExit(
        asyncio.run(
            run(symbols, args.interval, start, end, quality_only=args.quality_only)
        )
    )


if __name__ == "__main__":
    main()

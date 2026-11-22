"""Build Binance kline quality reports and candle-v1 features."""

import argparse
import asyncio
import json
from datetime import UTC, date, datetime, timedelta

from blockpulse.infrastructure.config.settings import get_settings
from blockpulse.infrastructure.database.repositories import Database
from blockpulse.infrastructure.observability import MetricsRegistry
from blockpulse.market_data.application.service import CandleFeatureService
from blockpulse.shared.time import interval_delta


async def run(
    symbols: list[str],
    interval: str,
    start_time: datetime,
    end_time: datetime,
    *,
    quality_only: bool = False,
    now: datetime | None = None,
) -> int:
    """Assess (and optionally feature-build) stored candles per symbol."""

    settings = get_settings()
    interval_delta(interval)  # fail fast on unsupported interval notation
    database = Database(settings.database_url)
    await database.create_schema()
    metrics = MetricsRegistry()
    service = CandleFeatureService(metrics=metrics)
    checked_at = now or datetime.now(UTC)
    try:
        async with database.sessions() as session:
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
                        f"valid={report.valid} issues={','.join(report.issues) or 'none'}"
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
                        f"valid={report.valid} issues={','.join(report.issues) or 'none'}"
                    )
                metrics.set_data_quality(f"binance:{normalized}:{interval}", report.valid)
        return 0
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

"""Application service building candle features from stored klines."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from blockpulse.domain.models import BinanceKline, FeatureSnapshot
from blockpulse.infrastructure.database.repositories import (
    BinanceKlineRepository,
    FeatureRepository,
    KlineQualityRepository,
)
from blockpulse.market_data.application.features import build_candle_features
from blockpulse.market_data.application.quality import (
    KlineQualityReport,
    assess_kline_quality,
    invalid_kline_open_times,
)
from blockpulse.shared.time import candle_is_closed, ensure_utc


class CandleFeatureMetricsSink(Protocol):
    """Application port for candle-feature telemetry."""

    def observe_candle_features(self, feature_name: str, count: int) -> None:
        """Record how many snapshots of one feature were built."""


@dataclass(frozen=True)
class CandleFeatureBuildResult:
    """Outcome of one feature build over a stored candle window."""

    candles_seen: int
    features_written: int
    features: tuple[FeatureSnapshot, ...]
    report: KlineQualityReport


class CandleFeatureService:
    """Assess stored-candle quality and persist past-only candle features."""

    def __init__(
        self,
        *,
        grace_intervals: int = 1,
        metrics: CandleFeatureMetricsSink | None = None,
    ) -> None:
        self.grace_intervals = grace_intervals
        self.metrics = metrics

    async def build_and_store(
        self,
        session: AsyncSession,
        symbol: str,
        interval: str,
        *,
        start: datetime,
        end: datetime,
        now: datetime,
    ) -> CandleFeatureBuildResult:
        """Assess quality, build features for closed candles, persist both."""

        normalized = symbol.upper()
        checked_at = ensure_utc(now)
        closed = await self._load_closed(session, normalized, interval, start, end, checked_at)
        invalid = invalid_kline_open_times(closed)
        report = assess_kline_quality(
            closed,
            symbol=normalized,
            interval=interval,
            checked_at=checked_at,
            grace_intervals=self.grace_intervals,
        )
        await KlineQualityRepository(session).add(report)
        features = build_candle_features(
            closed, interval=interval, invalid_open_times=frozenset(invalid)
        )
        written = await FeatureRepository(session).add_many(features)
        if self.metrics is not None:
            for name, count in Counter(f.feature_name for f in features).items():
                self.metrics.observe_candle_features(name, count)
        return CandleFeatureBuildResult(
            candles_seen=len(closed),
            features_written=written,
            features=tuple(features),
            report=report,
        )

    async def assess_and_store(
        self,
        session: AsyncSession,
        symbol: str,
        interval: str,
        *,
        start: datetime,
        end: datetime,
        now: datetime,
    ) -> KlineQualityReport:
        """Assess and persist the quality report without building features."""

        normalized = symbol.upper()
        checked_at = ensure_utc(now)
        closed = await self._load_closed(session, normalized, interval, start, end, checked_at)
        report = assess_kline_quality(
            closed,
            symbol=normalized,
            interval=interval,
            checked_at=checked_at,
            grace_intervals=self.grace_intervals,
        )
        await KlineQualityRepository(session).add(report)
        return report

    @staticmethod
    async def _load_closed(
        session: AsyncSession,
        symbol: str,
        interval: str,
        start: datetime,
        end: datetime,
        now: datetime,
    ) -> list[BinanceKline]:
        candles = await BinanceKlineRepository(session).fetch_range(symbol, interval, start, end)
        return [c for c in candles if candle_is_closed(c.open_time, interval, now)]

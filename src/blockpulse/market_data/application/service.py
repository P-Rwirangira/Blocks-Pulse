"""Application services for stored-candle features and detection."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from blockpulse.chain_health.application.vectorization import build_feature_vectors
from blockpulse.domain.models import (
    AnomalyScore,
    BinanceKline,
    FeatureSnapshot,
    HealthStatus,
    IncidentEvidence,
)
from blockpulse.incidents.application.evidence import EvidencePackageBuilder
from blockpulse.incidents.application.service import IncidentService
from blockpulse.infrastructure.database.repositories import (
    AnomalyRepository,
    BinanceKlineRepository,
    DetectionCursorRepository,
    FeatureRepository,
    IncidentRepository,
    KlineQualityRepository,
    kline_quality_report_id,
)
from blockpulse.market_data.application.detection import (
    score_multivariate,
    score_univariate,
    split_features,
)
from blockpulse.market_data.application.features import (
    CANDLE_FEATURE_NAMES,
    build_candle_features,
)
from blockpulse.market_data.application.quality import (
    KlineQualityReport,
    assess_kline_quality,
    invalid_kline_open_times,
)
from blockpulse.shared.time import candle_is_closed, ensure_utc, interval_delta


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


class CandleDetectionMetricsSink(Protocol):
    """Application port for anomaly-detection telemetry."""

    def observe_anomaly(self, detector: str, severity: str) -> None:
        """Record one detector output."""


@dataclass(frozen=True)
class CandleDetectionResult:
    """Outcome of one detector run over a stored candle window."""

    candles_seen: int
    scores_written: int
    incidents_created: int
    incidents_deduplicated: int
    quality: KlineQualityReport
    p_values: dict[datetime, float]


class CandleDetectionService:
    """Score closed candles (L1 quality, L2 univariate, L3 conformal IF)
    and create deduplicated incidents for ensemble-confirmed anomalies."""

    def __init__(
        self,
        *,
        alpha: float = 0.01,
        train_candles: int = 1_500,
        calibration_candles: int = 500,
        contamination: float = 0.01,
        grace_intervals: int = 1,
        metrics: CandleDetectionMetricsSink | None = None,
    ) -> None:
        if not 0 < alpha <= 0.5:
            raise ValueError("alpha must be in (0, 0.5]")
        if train_candles < 2 or calibration_candles < 1:
            raise ValueError("train/calibration candle counts are too small")
        self.alpha = alpha
        self.train_candles = train_candles
        self.calibration_candles = calibration_candles
        self.contamination = contamination
        self.grace_intervals = grace_intervals
        self.metrics = metrics

    async def detect_and_store(
        self,
        session: AsyncSession,
        symbol: str,
        interval: str,
        *,
        start: datetime,
        end: datetime,
        now: datetime,
    ) -> CandleDetectionResult:
        """Run all detector layers over ``[start, end)`` and persist results."""

        normalized = symbol.upper()
        entity_id = f"{normalized}:{interval}"
        checked_at = ensure_utc(now)
        batch_start = ensure_utc(start)
        step = interval_delta(interval)
        incidents_created = 0
        incidents_deduplicated = 0
        incident_repository = IncidentRepository(session)
        incident_service = IncidentService()

        candles = await BinanceKlineRepository(session).fetch_range(
            normalized, interval, batch_start, end
        )
        closed = [c for c in candles if candle_is_closed(c.open_time, interval, checked_at)]
        report = assess_kline_quality(
            closed,
            symbol=normalized,
            interval=interval,
            checked_at=checked_at,
            grace_intervals=self.grace_intervals,
        )
        await KlineQualityRepository(session).add(report)

        # L1: data-quality incident (distinct from a market anomaly).
        if not report.valid:
            incident = incident_service.open_from_quality(report)
            report_id = kline_quality_report_id(report)
            incident = incident.model_copy(update={"evidence_ids": [report_id]})
            created, deduplicated = await self._create_incident(
                session, incident_repository, incident
            )
            incidents_created += created
            incidents_deduplicated += deduplicated
            if created:
                await incident_repository.add_evidence(
                    IncidentEvidence(
                        evidence_id="ev-" + sha256(
                            f"{incident.incident_id}|quality|{report_id}".encode()
                        ).hexdigest()[:24],
                        incident_id=incident.incident_id,
                        evidence_type="kline_quality_report",
                        source_id=report_id,
                        observed_at=report.checked_at,
                        summary=(
                            f"Quality issues: {', '.join(report.issues)} "
                            f"(missing={report.missing_count}, gaps={report.gap_count}, "
                            f"stale={report.stale})"
                        ),
                        payload={
                            "expected_count": report.expected_count,
                            "present_count": report.present_count,
                            "missing_count": report.missing_count,
                            "gap_count": report.gap_count,
                            "stale": report.stale,
                            "invalid_ohlc_count": report.invalid_ohlc_count,
                            "issues": list(report.issues),
                            "missing_open_times": [
                                t.isoformat() for t in report.missing_open_times
                            ],
                        },
                    )
                )

        # L2 + L3 over stored features (history fetched before the batch).
        lookback = step * (self.train_candles + self.calibration_candles + 200)
        all_features = await FeatureRepository(session).fetch_range(
            entity_id, batch_start - lookback, end
        )
        history, current = split_features(all_features, batch_start)
        scores = score_univariate(history, current)

        vectors = build_feature_vectors(all_features, CANDLE_FEATURE_NAMES)
        prior_vectors = [v for v in vectors if ensure_utc(v.measured_at) < batch_start]
        current_vectors = [v for v in vectors if ensure_utc(v.measured_at) >= batch_start]
        p_values: dict[datetime, float] = {}
        calibration = prior_vectors[-self.calibration_candles :]
        train = prior_vectors[: len(prior_vectors) - len(calibration)]
        if len(train) >= 2 and calibration and current_vectors:
            multivariate = score_multivariate(
                train,
                calibration,
                current_vectors,
                alpha=self.alpha,
                contamination=self.contamination,
            )
            scores.extend(multivariate.scores)
            p_values = multivariate.p_values

        written = await AnomalyRepository(session).add_many(scores)
        if self.metrics is not None:
            for score in scores:
                self.metrics.observe_anomaly(score.detector_name, score.severity.value)

        # Ensemble gate: incident when a calibrated L3 exceedance and at
        # least one L2 detector fire on the same candle, or when an L2
        # detector fires at critical severity (robust z >= 8): an extreme
        # univariate breach pages even if the multivariate model ranks the
        # candle as only moderately unusual.
        by_time: dict[datetime, list[AnomalyScore]] = defaultdict(list)
        for score in scores:
            by_time[ensure_utc(score.detected_at)].append(score)
        for detected_at in sorted(by_time):
            rows = by_time[detected_at]
            l2_rows = [r for r in rows if r.detector_name != "isolation_forest"]
            has_l3 = any(r.detector_name == "isolation_forest" for r in rows)
            has_l2_critical = any(r.severity is HealthStatus.CRITICAL for r in l2_rows)
            if not l2_rows or (not has_l3 and not has_l2_critical):
                continue
            severity = (
                HealthStatus.CRITICAL
                if any(r.severity is HealthStatus.CRITICAL for r in rows)
                else HealthStatus.WARNING
            )
            source = max(l2_rows, key=lambda r: r.score).model_copy(
                update={"severity": severity}
            )
            incident = incident_service.open_from_score(source)
            created, deduplicated = await self._create_incident(
                session, incident_repository, incident
            )
            incidents_created += created
            incidents_deduplicated += deduplicated
            if created:
                features_at = [
                    f for f in current if ensure_utc(f.measured_at) == detected_at
                ]
                package = EvidencePackageBuilder().build(
                    incident,
                    source,
                    features_at,
                    generated_at=checked_at,
                    quality_warnings=report.issues,
                )
                for evidence in package.evidence:
                    await incident_repository.add_evidence(evidence)

        if closed:
            await DetectionCursorRepository(session).advance(
                normalized,
                interval,
                max(ensure_utc(c.open_time) for c in closed),
                updated_at=checked_at,
            )
        return CandleDetectionResult(
            candles_seen=len(closed),
            scores_written=written,
            incidents_created=incidents_created,
            incidents_deduplicated=incidents_deduplicated,
            quality=report,
            p_values=p_values,
        )

    @staticmethod
    async def _create_incident(
        session: AsyncSession, repository: IncidentRepository, incident
    ) -> tuple[int, int]:
        """Create unless an active incident with the fingerprint already exists."""

        if incident.fingerprint is not None:
            active = await repository.get_active_by_fingerprint(incident.fingerprint)
            if active is not None:
                return 0, 1
        return (1, 0) if await repository.add(incident) else (0, 1)

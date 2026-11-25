"""Async read-only database tools for grounded incident investigations.

Handlers validate arguments with pydantic (extra fields forbidden, bounded
ranges/limits), read only through repositories, and return structured
results plus evidence records that can be appended to the investigation
evidence package so claims can cite — and be verified against — them.
No tool accepts SQL or arbitrary queries from the model.
"""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from blockpulse.domain.models import (
    AnomalyScore,
    EvidencePackage,
    Incident,
    IncidentEvidence,
)
from blockpulse.infrastructure.database.repositories import (
    BinanceKlineRepository,
    FeatureRepository,
    KlineQualityRepository,
)
from blockpulse.shared.time import ensure_utc, interval_delta

from .tools import ToolRequest, ToolResult

MAX_WINDOW_DAYS = 366
MAX_CANDLES = 500


class _ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _WindowArgs(_ToolArgs):
    symbol: str = Field(min_length=1, max_length=30)
    interval: str = Field(min_length=1, max_length=10)
    start: datetime
    end: datetime

    @model_validator(mode="after")
    def _check_window(self) -> "_WindowArgs":
        if ensure_utc(self.end) <= ensure_utc(self.start):
            raise ValueError("end must be after start")
        if ensure_utc(self.end) - ensure_utc(self.start) > timedelta(days=MAX_WINDOW_DAYS):
            raise ValueError(f"window must not exceed {MAX_WINDOW_DAYS} days")
        interval_delta(self.interval)  # raises on unsupported notation
        return self


class _CandlesArgs(_WindowArgs):
    limit: int = Field(default=100, ge=1, le=MAX_CANDLES)


class _FeaturesLatestArgs(_ToolArgs):
    entity_id: str | None = Field(default=None, max_length=160)
    as_of: datetime | None = None
    limit_per_feature: int = Field(default=1, ge=1, le=5)


class _DetectorEvidenceArgs(_ToolArgs):
    pass


class _QualityStatusArgs(_ToolArgs):
    symbol: str = Field(min_length=1, max_length=30)
    interval: str = Field(min_length=1, max_length=10)


@dataclass(frozen=True)
class ToolExecution:
    """One tool call outcome: structured result plus appendable evidence."""

    result: ToolResult
    evidence: list[IncidentEvidence]


class DbInvestigationTools:
    """Database-backed tools bound to one incident investigation."""

    def __init__(
        self,
        session: AsyncSession,
        package: EvidencePackage,
        incident: Incident,
        anomaly: AnomalyScore | None,
    ) -> None:
        self.session = session
        self.package = package
        self.incident = incident
        self.anomaly = anomaly

    async def execute(self, request: ToolRequest) -> ToolExecution:
        handlers = {
            "market.window_summary": self._window_summary,
            "market.candles": self._candles,
            "features.latest": self._features_latest,
            "detector.evidence": self._detector_evidence,
            "quality.status": self._quality_status,
        }
        handler = handlers.get(request.tool_name)
        if handler is None:
            raise ValueError(f"Unknown investigation tool: {request.tool_name}")
        return await handler(request.arguments)

    def _evidence(
        self, tool: str, source_id: str, observed_at: datetime, summary: str, payload: dict
    ) -> IncidentEvidence:
        return IncidentEvidence(
            evidence_id="ev-"
            + sha256(f"{self.incident.incident_id}|{tool}|{source_id}".encode()).hexdigest()[:24],
            incident_id=self.incident.incident_id,
            evidence_type=tool,
            source_id=source_id,
            observed_at=ensure_utc(observed_at),
            summary=summary,
            payload=payload,
        )

    async def _window_summary(self, arguments: dict[str, Any]) -> ToolExecution:
        args = _validate(_WindowArgs, arguments)
        symbol = args.symbol.upper()
        candles = await BinanceKlineRepository(self.session).fetch_range(
            symbol, args.interval, ensure_utc(args.start), ensure_utc(args.end)
        )
        if candles:
            returns = [
                abs(math.log(current.close_price / previous.close_price))
                for previous, current in zip(candles, candles[1:], strict=False)
                if previous.close_price > 0 and current.close_price > 0
            ]
            data = {
                "symbol": symbol,
                "interval": args.interval,
                "candles": len(candles),
                "first_open_time": ensure_utc(candles[0].open_time).isoformat(),
                "last_open_time": ensure_utc(candles[-1].open_time).isoformat(),
                "first_close": candles[0].close_price,
                "last_close": candles[-1].close_price,
                "return_fraction": (
                    candles[-1].close_price / candles[0].close_price - 1
                    if candles[0].close_price > 0
                    else 0.0
                ),
                "total_volume": sum(c.volume for c in candles),
                "max_abs_hourly_log_return": max(returns, default=0.0),
            }
            observed_at = candles[-1].open_time
        else:
            data = {"symbol": symbol, "interval": args.interval, "candles": 0, "total_volume": 0.0}
            observed_at = args.start
        source_id = (
            f"{symbol}:{args.interval}:{ensure_utc(args.start).isoformat()}"
            f"..{ensure_utc(args.end).isoformat()}"
        )
        evidence = self._evidence(
            "market.window_summary",
            source_id,
            observed_at,
            f"{symbol} {args.interval}: {data['candles']} candles in window",
            data,
        )
        return ToolExecution(
            ToolResult(
                tool_name="market.window_summary", data=data, evidence_ids=[evidence.evidence_id]
            ),
            [evidence],
        )

    async def _candles(self, arguments: dict[str, Any]) -> ToolExecution:
        args = _validate(_CandlesArgs, arguments)
        symbol = args.symbol.upper()
        candles = await BinanceKlineRepository(self.session).fetch_range(
            symbol, args.interval, ensure_utc(args.start), ensure_utc(args.end)
        )
        selected = candles[: args.limit]
        data = {
            "symbol": symbol,
            "interval": args.interval,
            "candles": [
                {
                    "open_time": ensure_utc(c.open_time).isoformat(),
                    "open_price": c.open_price,
                    "high_price": c.high_price,
                    "low_price": c.low_price,
                    "close_price": c.close_price,
                    "volume": c.volume,
                    "quote_volume": c.quote_volume,
                    "trade_count": c.trade_count,
                }
                for c in selected
            ],
        }
        source_id = (
            f"{symbol}:{args.interval}:candles:{ensure_utc(args.start).isoformat()}"
            f"..{ensure_utc(args.end).isoformat()}"
        )
        observed_at = selected[-1].open_time if selected else args.start
        evidence = self._evidence(
            "market.candles",
            source_id,
            observed_at,
            f"{symbol} {args.interval}: first {len(selected)} candles in window",
            data,
        )
        return ToolExecution(
            ToolResult(tool_name="market.candles", data=data, evidence_ids=[evidence.evidence_id]),
            [evidence],
        )

    async def _features_latest(self, arguments: dict[str, Any]) -> ToolExecution:
        args = _validate(_FeaturesLatestArgs, arguments)
        entity_id = args.entity_id or (self.anomaly.entity_id if self.anomaly else None)
        if not entity_id:
            raise ValueError("entity_id is required when no anomaly is loaded")
        default_as_of = (
            self.anomaly.detected_at if self.anomaly else self.incident.created_at
        )
        as_of = ensure_utc(args.as_of or default_as_of)
        fetched = await FeatureRepository(self.session).fetch_range(
            entity_id, as_of - timedelta(days=30), as_of + timedelta(seconds=1)
        )
        by_name: dict[str, list[float]] = {}
        for feature in fetched:
            by_name.setdefault(feature.feature_name, []).append(float(feature.value))
        latest = {
            name: values[-args.limit_per_feature :]
            for name, values in sorted(by_name.items())
        }
        data = {
            "entity_id": entity_id,
            "as_of": as_of.isoformat(),
            "features": {
                name: (values[-1] if len(values) == 1 else values)
                for name, values in latest.items()
            },
        }
        source_id = f"{entity_id}:latest:{as_of.isoformat()}"
        evidence = self._evidence(
            "features.latest",
            source_id,
            as_of,
            f"Latest features for {entity_id} as of {as_of.isoformat()}",
            data,
        )
        return ToolExecution(
            ToolResult(tool_name="features.latest", data=data, evidence_ids=[evidence.evidence_id]),
            [evidence],
        )

    async def _detector_evidence(self, arguments: dict[str, Any]) -> ToolExecution:
        _validate(_DetectorEvidenceArgs, arguments)
        if self.anomaly is None:
            data = {"available": False}
            return ToolExecution(
                ToolResult(tool_name="detector.evidence", data=data, evidence_ids=[]), []
            )
        data = self.anomaly.model_dump(mode="json")
        package_item = next(
            (item for item in self.package.evidence if item.source_id == self.anomaly.anomaly_id),
            None,
        )
        return ToolExecution(
            ToolResult(
                tool_name="detector.evidence",
                data=data,
                evidence_ids=[package_item.evidence_id] if package_item else [],
            ),
            [],
        )

    async def _quality_status(self, arguments: dict[str, Any]) -> ToolExecution:
        args = _validate(_QualityStatusArgs, arguments)
        symbol = args.symbol.upper()
        rows = await KlineQualityRepository(self.session).recent(symbol, args.interval, limit=1)
        if not rows:
            data = {"symbol": symbol, "interval": args.interval, "available": False}
            observed_at = self.incident.created_at
        else:
            row = rows[0]
            data = {
                "symbol": symbol,
                "interval": args.interval,
                "available": True,
                "valid": not row.issues,
                "issues": list(row.issues),
                "expected_count": row.expected_count,
                "present_count": row.present_count,
                "missing_count": row.missing_count,
                "gap_count": row.gap_count,
                "stale": bool(row.stale),
                "invalid_ohlc_count": row.invalid_ohlc_count,
                "checked_at": ensure_utc(row.checked_at).isoformat(),
            }
            observed_at = row.checked_at
        source_id = f"{symbol}:{args.interval}:quality"
        evidence = self._evidence(
            "quality.status",
            source_id,
            observed_at,
            f"Latest quality report for {symbol}:{args.interval}",
            data,
        )
        return ToolExecution(
            ToolResult(tool_name="quality.status", data=data, evidence_ids=[evidence.evidence_id]),
            [evidence],
        )


def _validate(model: type[BaseModel], arguments: dict[str, Any]):
    try:
        return model.model_validate(arguments)
    except ValidationError as exc:
        raise ValueError(
            f"invalid arguments for {model.__name__}: {exc.error_count()} error(s)"
        ) from exc


INVESTIGATION_TOOL_NAMES: tuple[str, ...] = (
    "incident.summary",
    "incident.evidence",
    "market.window_summary",
    "market.candles",
    "features.latest",
    "detector.evidence",
    "quality.status",
)

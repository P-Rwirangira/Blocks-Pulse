"""Known-event study over real market windows (weak labels).

Candidates are documented historical stress events. Each candidate is
verified against the stored real candles themselves (returns/volume
extremes inside the window) before any hit/miss is reported, and retained
only if the data confirms stress. Results are retrospective and
selection-biased by construction: a sanity study, never an accuracy claim.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from statistics import median

from blockpulse.domain.models import BinanceKline
from blockpulse.shared.time import ensure_utc

# A window counts as confirmed stress when any of these is reached in data.
STRESS_MAX_ABS_LOG_RETURN = 0.03
STRESS_TOTAL_RETURN = 0.08
STRESS_VOLUME_RATIO = 3.0
ALERT_TOLERANCE = timedelta(hours=2)


@dataclass(frozen=True, slots=True)
class KnownEvent:
    """One documented historical stress window (UTC, end exclusive)."""

    name: str
    start: datetime
    end: datetime
    description: str
    source_note: str


@dataclass(frozen=True, slots=True)
class EventStudyResult:
    """Data-verification and alert hit/miss outcome for one event."""

    event: KnownEvent
    verified: bool
    evidence: str
    hit: bool | None
    first_alert_at: datetime | None


def _utc(year: int, month: int, day: int, hour: int = 0) -> datetime:
    return datetime(year, month, day, hour, tzinfo=UTC)


KNOWN_EVENTS: tuple[KnownEvent, ...] = (
    KnownEvent(
        name="2024-08-05 global selloff",
        start=_utc(2024, 8, 5),
        end=_utc(2024, 8, 5, 12),
        description="Yen carry-trade unwind triggered a global risk selloff; "
        "BTC fell sharply intraday.",
        source_note="Contemporary public market reporting, 2024-08-05.",
    ),
    KnownEvent(
        name="2024-03-14 BTC record-high reversal",
        start=_utc(2024, 3, 14),
        end=_utc(2024, 3, 15),
        description="BTC printed a record high then reversed sharply intraday.",
        source_note="Contemporary public market reporting, 2024-03-14.",
    ),
    KnownEvent(
        name="2025-02-03 tariff plunge",
        start=_utc(2025, 2, 3),
        end=_utc(2025, 2, 4),
        description="Tariff announcements triggered a rapid crypto selloff.",
        source_note="Contemporary public market reporting, 2025-02-03.",
    ),
    KnownEvent(
        name="2025-10-10 flash crash",
        start=_utc(2025, 10, 10),
        end=_utc(2025, 10, 11, 12),
        description="Mass liquidation cascade crashed crypto prices within hours.",
        source_note="Contemporary public market reporting, 2025-10-10/11.",
    ),
)


def verify_event(event: KnownEvent, candles: Sequence[BinanceKline]) -> tuple[bool, str]:
    """Confirm from stored real candles that the window shows stress."""

    start, end = ensure_utc(event.start), ensure_utc(event.end)
    ordered = sorted(
        (c for c in candles if start <= ensure_utc(c.open_time) < end),
        key=lambda c: ensure_utc(c.open_time),
    )
    if len(ordered) < 2:
        return False, f"insufficient real candles in window: {len(ordered)}"
    returns = [
        abs(math.log(current.close_price / previous.close_price))
        for previous, current in zip(ordered, ordered[1:], strict=False)
        if previous.close_price > 0 and current.close_price > 0
    ]
    max_abs_return = max(returns, default=0.0)
    total_return = ordered[-1].close_price / ordered[0].close_price - 1
    baseline = median([c.volume for c in ordered]) or 0.0
    max_volume_ratio = (
        max(c.volume for c in ordered) / baseline if baseline > 0 else 0.0
    )
    verified = (
        max_abs_return >= STRESS_MAX_ABS_LOG_RETURN
        or abs(total_return) >= STRESS_TOTAL_RETURN
        or max_volume_ratio >= STRESS_VOLUME_RATIO
    )
    evidence = (
        f"candles={len(ordered)} max_abs_log_return={max_abs_return:.3f} "
        f"total_return={total_return:+.1%} max_volume_ratio={max_volume_ratio:.1f}x"
    )
    return verified, evidence


def evaluate_event(
    event: KnownEvent,
    candles: Sequence[BinanceKline],
    alert_timestamps: Sequence[datetime],
    *,
    tolerance: timedelta = ALERT_TOLERANCE,
) -> EventStudyResult:
    """Verify stress in data, then report whether an alert landed nearby."""

    verified, evidence = verify_event(event, candles)
    if not verified:
        return EventStudyResult(
            event=event, verified=False, evidence=evidence, hit=None, first_alert_at=None
        )
    window_start = ensure_utc(event.start) - tolerance
    window_end = ensure_utc(event.end) + tolerance
    hits = sorted(
        ensure_utc(t) for t in alert_timestamps if window_start <= ensure_utc(t) <= window_end
    )
    return EventStudyResult(
        event=event,
        verified=True,
        evidence=evidence,
        hit=bool(hits),
        first_alert_at=hits[0] if hits else None,
    )


def study_known_events(
    candles: Sequence[BinanceKline],
    alert_timestamps: Sequence[datetime],
    events: Sequence[KnownEvent] = KNOWN_EVENTS,
) -> list[EventStudyResult]:
    """Run the known-event study for one symbol's real candles."""

    return [evaluate_event(event, candles, alert_timestamps) for event in events]

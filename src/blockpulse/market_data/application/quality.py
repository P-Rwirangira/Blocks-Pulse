"""Data-quality assessment for stored Binance klines.

Ingestion already rejects malformed rows, but quality is re-assessed over
the stored series before features are built: completeness against the
expected candle grid, gap runs, staleness relative to the check time, and
OHLC invariants as defence in depth.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from blockpulse.domain.models import BinanceKline
from blockpulse.shared.time import ensure_utc, interval_delta

MAX_STORED_MISSING = 100


@dataclass(frozen=True, slots=True)
class KlineQualityReport:
    """Evidence-backed quality result for one symbol/interval window."""

    symbol: str
    interval: str
    checked_at: datetime
    expected_count: int
    present_count: int
    missing_count: int
    gap_count: int
    stale: bool
    invalid_ohlc_count: int
    issues: tuple[str, ...]
    missing_open_times: tuple[datetime, ...] = ()

    @property
    def valid(self) -> bool:
        """Return whether the window is suitable for downstream features."""

        return not self.issues


def invalid_kline_open_times(candles: Sequence[BinanceKline]) -> set[datetime]:
    """Return open times of stored candles violating OHLC/value invariants."""

    invalid: set[datetime] = set()
    for candle in candles:
        open_time = ensure_utc(candle.open_time)
        close_time = ensure_utc(candle.close_time)
        values = [
            candle.open_price,
            candle.high_price,
            candle.low_price,
            candle.close_price,
            candle.volume,
            candle.quote_volume,
            candle.taker_buy_volume,
            candle.taker_buy_quote_volume,
        ]
        if (
            close_time <= open_time
            or candle.high_price < candle.low_price
            or not candle.low_price <= candle.open_price <= candle.high_price
            or not candle.low_price <= candle.close_price <= candle.high_price
            or candle.trade_count < 0
            or any(value < 0 for value in values)
        ):
            invalid.add(open_time)
    return invalid


def assess_kline_quality(
    candles: Sequence[BinanceKline],
    *,
    symbol: str,
    interval: str,
    checked_at: datetime,
    grace_intervals: int = 1,
) -> KlineQualityReport:
    """Assess completeness, gaps, staleness, and invariants for stored candles."""

    if grace_intervals < 0:
        raise ValueError("grace_intervals must be non-negative")
    step = interval_delta(interval)
    checked = ensure_utc(checked_at)
    ordered = sorted(ensure_utc(candle.open_time) for candle in candles)
    present = set(ordered)
    invalid = invalid_kline_open_times(candles)

    if not ordered:
        return KlineQualityReport(
            symbol=symbol,
            interval=interval,
            checked_at=checked,
            expected_count=0,
            present_count=0,
            missing_count=0,
            gap_count=0,
            stale=True,
            invalid_ohlc_count=0,
            issues=("no_candles",),
        )

    first = ordered[0]
    latest = ordered[-1]
    # Last candle that should be complete by checked_at (close boundary <= checked).
    last_complete = first
    if checked - step >= first:
        whole_steps = int((checked - step - first) // step)
        last_complete = first + whole_steps * step
    expected: list[datetime] = []
    cursor = first
    while cursor <= last_complete:
        expected.append(cursor)
        cursor += step
    missing = [open_time for open_time in expected if open_time not in present]

    gap_count = 0
    previous_missing = False
    for open_time in expected:
        is_missing = open_time not in present
        if is_missing and not previous_missing:
            gap_count += 1
        previous_missing = is_missing

    stale = checked > latest + step + grace_intervals * step
    issues: list[str] = []
    if missing:
        issues.append("missing_candles")
    if stale:
        issues.append("stale_candles")
    if invalid:
        issues.append("invalid_ohlc_rows")

    return KlineQualityReport(
        symbol=symbol,
        interval=interval,
        checked_at=checked,
        expected_count=len(expected),
        present_count=len(present),
        missing_count=len(missing),
        gap_count=gap_count,
        stale=stale,
        invalid_ohlc_count=len(invalid),
        issues=tuple(issues),
        missing_open_times=tuple(missing[:MAX_STORED_MISSING]),
    )

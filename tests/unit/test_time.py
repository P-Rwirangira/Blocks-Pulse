from datetime import UTC, datetime, timedelta, timezone

import pytest

from blockpulse.shared.time import (
    candle_close_boundary,
    candle_is_closed,
    ensure_utc,
    interval_delta,
    next_open_time,
)

PLUS_TWO = timezone(timedelta(hours=2))


def test_ensure_utc_assumes_utc_for_naive_values() -> None:
    naive = datetime(2026, 11, 18, 12, 0)
    assert ensure_utc(naive) == datetime(2026, 11, 18, 12, 0, tzinfo=UTC)


def test_ensure_utc_converts_aware_values() -> None:
    aware = datetime(2026, 11, 18, 14, 0, tzinfo=PLUS_TWO)
    assert ensure_utc(aware) == datetime(2026, 11, 18, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("interval", "expected"),
    [
        ("1m", timedelta(minutes=1)),
        ("15m", timedelta(minutes=15)),
        ("1h", timedelta(hours=1)),
        ("4h", timedelta(hours=4)),
        ("1d", timedelta(days=1)),
        ("1w", timedelta(weeks=1)),
    ],
)
def test_interval_delta(interval: str, expected: timedelta) -> None:
    assert interval_delta(interval) == expected


@pytest.mark.parametrize("interval", ["", "1", "h", "1M", "1s", "xh", "-1h"])
def test_interval_delta_rejects_unsupported_interval(interval: str) -> None:
    with pytest.raises(ValueError, match="unsupported"):
        interval_delta(interval)


def test_candle_close_boundary_and_next_open_time() -> None:
    open_time = datetime(2026, 11, 18, 0, tzinfo=UTC)
    assert candle_close_boundary(open_time, "1h") == datetime(2026, 11, 18, 1, tzinfo=UTC)
    assert next_open_time(open_time, "1h") == datetime(2026, 11, 18, 1, tzinfo=UTC)


def test_candle_is_closed_at_boundary() -> None:
    open_time = datetime(2026, 11, 18, 0, tzinfo=UTC)
    assert candle_is_closed(open_time, "1h", datetime(2026, 11, 18, 0, 59, 59, tzinfo=UTC)) is False
    assert candle_is_closed(open_time, "1h", datetime(2026, 11, 18, 1, 0, tzinfo=UTC)) is True


def test_candle_helpers_accept_naive_storage_datetimes() -> None:
    open_time = datetime(2026, 11, 18, 0)  # as returned by SQLite
    now = datetime(2026, 11, 18, 2, 30, tzinfo=PLUS_TWO)  # 00:30 UTC
    assert candle_is_closed(open_time, "1h", now) is False
    assert next_open_time(open_time, "1h") == datetime(2026, 11, 18, 1, tzinfo=UTC)

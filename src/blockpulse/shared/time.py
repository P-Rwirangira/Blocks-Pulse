"""UTC-safe candle time helpers shared by ingestion paths."""

from datetime import UTC, datetime, timedelta

_INTERVAL_UNITS = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
_INTERVAL_MINUTES = {"m": 1, "h": 60, "d": 1_440, "w": 10_080}


def _parse_interval(interval: str) -> tuple[int, str]:
    """Split Binance interval notation into ``(count, suffix)`` or raise."""

    if len(interval) < 2 or interval[-1] not in _INTERVAL_UNITS or not interval[:-1].isdigit():
        raise ValueError(f"unsupported Binance interval: {interval}")
    return int(interval[:-1]), interval[-1]


def ensure_utc(value: datetime) -> datetime:
    """Return an aware UTC datetime.

    SQLite drops timezone metadata on round-trip, so a naive value read
    from storage is assumed to already be UTC; aware values are converted.
    """

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def interval_delta(interval: str) -> timedelta:
    """Translate Binance interval notation (``1m``, ``15m``, ``1h``, ``1d``) into a duration."""

    count, suffix = _parse_interval(interval)
    return timedelta(**{_INTERVAL_UNITS[suffix]: count})


def interval_minutes(interval: str) -> int:
    """Return the length of one Binance interval in whole minutes."""

    count, suffix = _parse_interval(interval)
    return count * _INTERVAL_MINUTES[suffix]


def candle_close_boundary(open_time: datetime, interval: str) -> datetime:
    """Return the first instant at which the candle is complete (exclusive end)."""

    return ensure_utc(open_time) + interval_delta(interval)


def candle_is_closed(open_time: datetime, interval: str, now: datetime) -> bool:
    """Return whether the candle starting at ``open_time`` has fully elapsed by ``now``."""

    return candle_close_boundary(open_time, interval) <= ensure_utc(now)


def next_open_time(open_time: datetime, interval: str) -> datetime:
    """Return the open time of the candle following ``open_time``."""

    return candle_close_boundary(open_time, interval)

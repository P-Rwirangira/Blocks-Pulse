from datetime import timedelta

from blockpulse.domain.models import BinanceKline
from blockpulse.market_data.application.events import (
    KNOWN_EVENTS,
    evaluate_event,
    study_known_events,
    verify_event,
)


def _candles(event, closes: list[float]) -> list[BinanceKline]:
    step = timedelta(hours=1)
    if (event.end - event.start) > step * len(closes):
        step = (event.end - event.start) / len(closes)
    candles = []
    for index, close in enumerate(closes):
        open_time = event.start + step * index
        candles.append(
            BinanceKline(
                symbol="ETHUSDT",
                interval="1h",
                open_time=open_time,
                close_time=open_time + step - timedelta(milliseconds=1),
                open_price=close,
                high_price=close * 1.01,
                low_price=close * 0.99,
                close_price=close,
                volume=100.0,
                quote_volume=100.0 * close,
                trade_count=50,
                taker_buy_volume=50.0,
                taker_buy_quote_volume=50.0 * close,
                collected_at=open_time + step,
                raw_payload=[index],
            )
        )
    return candles


def test_stress_window_verifies_and_hits() -> None:
    event = KNOWN_EVENTS[0]
    # -6% hourly steps: unambiguous stress in the stored data itself.
    closes = [100.0 * (0.94**i) for i in range(13)]
    candles = _candles(event, closes)
    verified, evidence = verify_event(event, candles)
    assert verified
    assert "max_abs_log_return" in evidence

    alert_at = event.start + timedelta(hours=2)
    result = evaluate_event(event, candles, [alert_at])
    assert result.verified and result.hit is True
    assert result.first_alert_at == alert_at


def test_calm_window_is_not_verified() -> None:
    event = KNOWN_EVENTS[0]
    candles = _candles(event, [100.0] * 13)
    result = evaluate_event(event, candles, [event.start])
    assert result.verified is False
    assert result.hit is None


def test_verified_event_without_alert_is_a_miss() -> None:
    event = KNOWN_EVENTS[0]
    candles = _candles(event, [100.0 * (0.94**i) for i in range(13)])
    result = evaluate_event(event, candles, [])
    assert result.verified and result.hit is False


def test_study_covers_all_known_events() -> None:
    results = study_known_events([], [])
    assert [r.event.name for r in results] == [e.name for e in KNOWN_EVENTS]
    assert all(not r.verified for r in results)

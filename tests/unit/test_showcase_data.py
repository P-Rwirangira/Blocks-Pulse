from showcase.data import (
    candles_frame,
    events_frame,
    folds_frame,
    parse_entity,
    parse_freshness,
)


def _evaluation() -> dict:
    return {
        "symbols": {
            "ETHUSDT": {
                "folds": [
                    {
                        "fold_index": 0,
                        "test_start": "2024-01-01T00:00:00+00:00",
                        "test_end": "2024-01-31T00:00:00+00:00",
                        "alerts": 3,
                        "alerts_per_day": 0.1,
                        "empirical_p_rate": 0.04,
                    }
                ],
                "events": [
                    {
                        "event": {"name": "2024-08-05 global selloff"},
                        "verified": True,
                        "hit": True,
                        "evidence": "candles=12",
                    },
                    {
                        "event": {"name": "2025-10-10 flash crash"},
                        "verified": False,
                        "hit": None,
                        "evidence": "insufficient candles",
                    },
                ],
            }
        }
    }


def test_folds_frame_parses_dates() -> None:
    frame = folds_frame(_evaluation(), "ETHUSDT")
    assert len(frame) == 1
    assert str(frame.iloc[0]["test_start"].date()) == "2024-01-01"
    assert frame.iloc[0]["alerts_per_day"] == 0.1


def test_events_frame_shape() -> None:
    frame = events_frame(_evaluation(), "ETHUSDT")
    assert list(frame["event"]) == ["2024-08-05 global selloff", "2025-10-10 flash crash"]
    assert frame.iloc[1]["hit"] is None


def test_candles_frame_sorts_ascending() -> None:
    payload = [
        {"open_time": "2026-11-18T02:00:00Z", "close_price": 3.0, "volume": 30.0},
        {"open_time": "2026-11-18T00:00:00Z", "close_price": 1.0, "volume": 10.0},
        {"open_time": "2026-11-18T01:00:00Z", "close_price": 2.0, "volume": 20.0},
    ]
    frame = candles_frame(payload)
    assert list(frame["close_price"]) == [1.0, 2.0, 3.0]


def test_parse_entity_and_freshness() -> None:
    assert parse_entity("ETHUSDT:1h") == ("ETHUSDT", "1h")
    assert parse_entity("ETHUSDT") is None
    assert parse_entity(":1h") is None
    metrics = (
        'blockpulse_binance_freshness_lag_seconds{interval="1h",symbol="ETHUSDT"} 2218.5\n'
        'blockpulse_binance_freshness_lag_seconds{interval="1h",symbol="BTCUSDT"} 60.0\n'
    )
    assert parse_freshness(metrics, "ETHUSDT", "1h") == 2218.5
    assert parse_freshness(metrics, "SOLUSDT", "1h") is None

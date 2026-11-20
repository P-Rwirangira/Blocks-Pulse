import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from blockpulse.interfaces.cli.binance_backfill import interval_delta
from blockpulse.market_data.adapters.binance.spot import (
    BinanceMarketDataError,
    BinanceRateLimitError,
    BinanceSpotClient,
)


def test_binance_kline_normalization_preserves_raw_row() -> None:
    row = [
        1_700_000_000_000,
        "2000.0",
        "2100.0",
        "1900.0",
        "2050.0",
        "12.5",
        1_700_003_599_999,
        "25000.0",
        42,
        "6.2",
        "12400.0",
        "0",
    ]
    collected_at = datetime.now(UTC)
    kline = BinanceSpotClient._normalize(row, "ETHUSDT", "1h", collected_at)

    assert kline.symbol == "ETHUSDT"
    assert kline.open_price == 2000.0
    assert kline.trade_count == 42
    assert kline.raw_payload == row


@pytest.mark.parametrize(
    ("interval", "expected"),
    [("1m", timedelta(minutes=1)), ("1h", timedelta(hours=1)), ("1d", timedelta(days=1))],
)
def test_interval_delta(interval: str, expected: timedelta) -> None:
    assert interval_delta(interval) == expected


def test_interval_delta_rejects_unsupported_interval() -> None:
    with pytest.raises(ValueError, match="unsupported"):
        interval_delta("1M")


def _retry_harness(responses: list[httpx.Response | Exception], **client_kwargs):
    """Build a client over a scripted transport with a recording fake sleep."""

    calls = {"count": 0}
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        item = responses[min(calls["count"] - 1, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return item

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)

    client = BinanceSpotClient(
        transport=httpx.MockTransport(handler),
        sleep=fake_sleep,
        backoff_base_seconds=0.01,
        **client_kwargs,
    )
    return client, calls, delays


START = datetime(2026, 11, 18, tzinfo=UTC)
END = datetime(2026, 11, 19, tzinfo=UTC)


def test_client_retries_server_errors_then_succeeds() -> None:
    async def scenario() -> None:
        client, calls, delays = _retry_harness(
            [httpx.Response(500), httpx.Response(502), httpx.Response(200, json=[])]
        )
        try:
            assert await client.klines("ETHUSDT", "1h", START, END) == []
            assert calls["count"] == 3
            assert len(delays) == 2
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_client_honours_retry_after_on_429() -> None:
    async def scenario() -> None:
        client, calls, delays = _retry_harness(
            [httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(200, json=[])]
        )
        try:
            assert await client.klines("ETHUSDT", "1h", START, END) == []
            assert calls["count"] == 2
            assert delays == [2.0]
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_client_does_not_retry_418_without_retry_after() -> None:
    async def scenario() -> None:
        client, calls, _ = _retry_harness([httpx.Response(418)])
        try:
            with pytest.raises(BinanceRateLimitError):
                await client.klines("ETHUSDT", "1h", START, END)
            assert calls["count"] == 1
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_client_retries_418_only_with_retry_after() -> None:
    async def scenario() -> None:
        client, calls, delays = _retry_harness(
            [httpx.Response(418, headers={"Retry-After": "5"}), httpx.Response(200, json=[])]
        )
        try:
            assert await client.klines("ETHUSDT", "1h", START, END) == []
            assert calls["count"] == 2
            assert delays == [5.0]
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_client_does_not_retry_other_4xx() -> None:
    async def scenario() -> None:
        client, calls, _ = _retry_harness([httpx.Response(400, json={"code": -1121})])
        try:
            with pytest.raises(BinanceMarketDataError):
                await client.klines("ETHUSDT", "1h", START, END)
            assert calls["count"] == 1
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_client_retries_transport_errors_until_exhausted() -> None:
    async def scenario() -> None:
        client, calls, delays = _retry_harness(
            [httpx.ReadTimeout("slow", request=httpx.Request("GET", "https://x"))],
            max_retries=2,
        )
        try:
            with pytest.raises(BinanceMarketDataError, match="transport"):
                await client.klines("ETHUSDT", "1h", START, END)
            assert calls["count"] == 3
            assert len(delays) == 2
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_client_rejects_non_list_payload() -> None:
    async def scenario() -> None:
        client, _, _ = _retry_harness([httpx.Response(200, json={"error": "bad symbol"})])
        try:
            with pytest.raises(BinanceMarketDataError, match="not a list"):
                await client.klines("ETHUSDT", "1h", START, END)
        finally:
            await client.aclose()

    asyncio.run(scenario())

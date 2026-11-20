"""Public Binance Spot REST adapter for historical and recent klines."""

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import ValidationError

from blockpulse.domain.models import BinanceKline, QuarantinedKline


class BinanceMarketDataError(RuntimeError):
    """Raised when Binance returns an invalid or unsuccessful market-data response."""


class BinanceRateLimitError(BinanceMarketDataError):
    """Raised when Binance signals an IP ban (HTTP 418); retrying immediately is unsafe."""


class _InvalidKlineRow(BinanceMarketDataError):
    """One source row failed validation and must be quarantined, not fatal."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


@dataclass(frozen=True)
class KlinePage:
    """One fetched page split into accepted candles and quarantined rows."""

    accepted: list[BinanceKline]
    quarantined: list[QuarantinedKline]


SleepFn = Callable[[float], Awaitable[None]]


class BinanceSpotClient:
    """Fetch public Binance Spot market data without authentication."""

    def __init__(
        self,
        base_url: str = "https://data-api.binance.vision",
        timeout_seconds: float = 15,
        *,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.5,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: SleepFn = asyncio.sleep,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        self._transport = transport
        self._sleep = sleep
        self._client: httpx.AsyncClient | None = None

    async def aclose(self) -> None:
        """Close the lazily created HTTP client, if any."""

        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _http_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.timeout_seconds, transport=self._transport
            )
        return self._client

    async def klines(
        self,
        symbol: str,
        interval: str,
        start_time: datetime,
        end_time: datetime,
        limit: int = 1_000,
    ) -> list[BinanceKline]:
        """Fetch one bounded klines page, returning only the accepted rows.

        Invalid rows are excluded (see :meth:`klines_page` to also receive
        them for quarantine); one malformed row no longer fails the page.
        """

        page = await self.klines_page(symbol, interval, start_time, end_time, limit)
        return page.accepted

    async def klines_page(
        self,
        symbol: str,
        interval: str,
        start_time: datetime,
        end_time: datetime,
        limit: int = 1_000,
    ) -> KlinePage:
        """Fetch one page, splitting valid candles from quarantined rows."""

        normalized_symbol, params = self._request_params(
            symbol, interval, start_time, end_time, limit
        )
        payload = await self._get_json(f"{self.base_url}/api/v3/klines", params)
        if not isinstance(payload, list):
            raise BinanceMarketDataError("Binance klines response was not a list")
        collected_at = datetime.now(UTC)
        accepted: list[BinanceKline] = []
        quarantined: list[QuarantinedKline] = []
        for row in payload:
            try:
                accepted.append(self._normalize(row, normalized_symbol, interval, collected_at))
            except _InvalidKlineRow as exc:
                quarantined.append(
                    QuarantinedKline(
                        symbol=normalized_symbol,
                        interval=interval,
                        reason=exc.reason,
                        raw_payload=row if isinstance(row, list) else [row],
                        received_at=collected_at,
                    )
                )
        return KlinePage(accepted=accepted, quarantined=quarantined)

    @staticmethod
    def _request_params(
        symbol: str,
        interval: str,
        start_time: datetime,
        end_time: datetime,
        limit: int,
    ) -> tuple[str, dict[str, Any]]:
        """Validate fetch boundaries and build Binance query parameters."""

        if start_time.tzinfo is None or end_time.tzinfo is None:
            raise ValueError("Binance kline boundaries must be timezone-aware")
        if end_time <= start_time:
            raise ValueError("end_time must be after start_time")
        if not 1 <= limit <= 1_000:
            raise ValueError("Binance kline limit must be between 1 and 1000")
        normalized_symbol = symbol.strip().upper()
        if not normalized_symbol:
            raise ValueError("symbol must not be empty")
        params = {
            "symbol": normalized_symbol,
            "interval": interval,
            "startTime": int(start_time.timestamp() * 1000),
            "endTime": int(end_time.timestamp() * 1000),
            "limit": limit,
        }
        return normalized_symbol, params

    async def _get_json(self, url: str, params: dict[str, Any]) -> Any:
        """GET JSON with bounded retries for transient failures.

        Retries transport errors, HTTP 429, and HTTP 5xx. HTTP 418 (IP ban)
        is only retried when Binance supplies a ``Retry-After`` delay;
        other 4xx responses fail immediately.
        """

        client = self._http_client()
        for attempt in range(self.max_retries + 1):
            try:
                response = await client.get(url, params=params)
            except httpx.TransportError as exc:
                if attempt < self.max_retries:
                    await self._sleep(self._backoff_delay(attempt))
                    continue
                raise BinanceMarketDataError(f"Binance transport failure: {exc}") from exc

            status = response.status_code
            if status == 418:
                retry_after = self._retry_after_seconds(response)
                if attempt < self.max_retries and retry_after is not None:
                    await self._sleep(retry_after)
                    continue
                raise BinanceRateLimitError(
                    "Binance returned HTTP 418 (IP ban); refusing to retry immediately"
                )
            if status == 429:
                if attempt < self.max_retries:
                    delay = self._retry_after_seconds(response) or self._backoff_delay(attempt)
                    await self._sleep(delay)
                    continue
                raise BinanceMarketDataError(
                    "Binance rate limit (HTTP 429) persisted after retries"
                )
            if status >= 500 and attempt < self.max_retries:
                await self._sleep(self._backoff_delay(attempt))
                continue

            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise BinanceMarketDataError(f"Binance request failed with HTTP {status}") from exc
            try:
                return response.json()
            except ValueError as exc:
                raise BinanceMarketDataError("Binance response was not valid JSON") from exc
        raise BinanceMarketDataError("Binance request failed after retries")  # pragma: no cover

    def _backoff_delay(self, attempt: int) -> float:
        """Exponential backoff with small jitter for retry ``attempt`` (0-based)."""

        base = self.backoff_base_seconds * (2**attempt)
        return base + random.uniform(0, 0.1 * base)

    @staticmethod
    def _retry_after_seconds(response: httpx.Response) -> float | None:
        """Parse a numeric ``Retry-After`` header (seconds), if present and valid."""

        raw = response.headers.get("Retry-After")
        if raw is None:
            return None
        try:
            value = float(raw)
        except ValueError:
            return None
        return value if value >= 0 else None

    @staticmethod
    def _normalize(row: Any, symbol: str, interval: str, collected_at: datetime) -> BinanceKline:
        """Normalize one raw row, raising :class:`_InvalidKlineRow` with a reason."""

        if not isinstance(row, list) or len(row) < 12:
            raise _InvalidKlineRow("malformed_row", "Binance kline row is incomplete")

        def timestamp(value: Any) -> datetime:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise _InvalidKlineRow("invalid_timestamp", "Binance kline timestamp is invalid")
            return datetime.fromtimestamp(value / 1000, tz=UTC)

        def number(value: Any) -> float:
            if isinstance(value, bool):
                raise _InvalidKlineRow("invalid_number", "Binance kline numeric field is invalid")
            try:
                return float(value)
            except (TypeError, ValueError) as exc:
                raise _InvalidKlineRow(
                    "invalid_number", "Binance kline numeric field is invalid"
                ) from exc

        def trade_count(value: Any) -> int:
            if isinstance(value, bool):
                raise _InvalidKlineRow("invalid_trade_count", "Binance trade count is invalid")
            try:
                return int(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise _InvalidKlineRow(
                    "invalid_trade_count", "Binance trade count is invalid"
                ) from exc

        open_time = timestamp(row[0])
        close_time = timestamp(row[6])
        open_price = number(row[1])
        high_price = number(row[2])
        low_price = number(row[3])
        close_price = number(row[4])
        volume = number(row[5])
        quote_volume = number(row[7])
        trades = trade_count(row[8])
        taker_buy_volume = number(row[9])
        taker_buy_quote_volume = number(row[10])

        if close_time <= open_time:
            raise _InvalidKlineRow("invalid_close_time", "Binance kline close precedes open")
        if high_price < low_price or not low_price <= open_price <= high_price:
            raise _InvalidKlineRow("invalid_ohlc", "Binance kline open outside high-low range")
        if not low_price <= close_price <= high_price:
            raise _InvalidKlineRow("invalid_ohlc", "Binance kline close outside high-low range")
        values = [open_price, high_price, low_price, close_price, volume, quote_volume]
        negative = trades < 0 or taker_buy_volume < 0 or taker_buy_quote_volume < 0
        if negative or any(item < 0 for item in values):
            raise _InvalidKlineRow("invalid_value", "Binance kline has a negative field")

        try:
            return BinanceKline(
                symbol=symbol,
                interval=interval,
                open_time=open_time,
                close_time=close_time,
                open_price=open_price,
                high_price=high_price,
                low_price=low_price,
                close_price=close_price,
                volume=volume,
                quote_volume=quote_volume,
                trade_count=trades,
                taker_buy_volume=taker_buy_volume,
                taker_buy_quote_volume=taker_buy_quote_volume,
                collected_at=collected_at,
                raw_payload=row,
            )
        except ValidationError as exc:
            raise _InvalidKlineRow(
                "invalid_value", "Binance kline failed domain validation"
            ) from exc

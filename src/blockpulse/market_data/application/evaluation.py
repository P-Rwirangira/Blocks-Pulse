"""Real-data evaluation utilities: dataset fingerprints and manifests.

Evaluation reads stored real Binance candles only. Nothing in this module
generates candles; the fingerprint pins exactly which real rows a result
was computed from so runs are reproducible against a known dataset.
"""

import json
from collections.abc import Sequence
from hashlib import sha256

from blockpulse.domain.models import BinanceKline, DatasetManifest
from blockpulse.shared.time import ensure_utc


def candle_content_hash(candles: Sequence[BinanceKline]) -> str:
    """Return a SHA-256 fingerprint over canonical candle rows.

    Rows are sorted by ``(symbol, interval, open_time)`` so input order
    does not affect the hash; any field change does.
    """

    def line(candle: BinanceKline) -> str:
        return json.dumps(
            [
                candle.symbol,
                candle.interval,
                ensure_utc(candle.open_time).isoformat(),
                ensure_utc(candle.close_time).isoformat(),
                candle.open_price,
                candle.high_price,
                candle.low_price,
                candle.close_price,
                candle.volume,
                candle.quote_volume,
                candle.trade_count,
                candle.taker_buy_volume,
                candle.taker_buy_quote_volume,
            ],
            separators=(",", ":"),
        )

    ordered = sorted(
        candles,
        key=lambda c: (c.symbol, c.interval, ensure_utc(c.open_time)),
    )
    digest = sha256()
    for candle in ordered:
        digest.update(line(candle).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def build_manifest(
    candles: Sequence[BinanceKline],
    *,
    fetched_at,
    source: str = "binance_spot_rest",
) -> DatasetManifest:
    """Build a pinned manifest for one symbol/interval of real candles."""

    if not candles:
        raise ValueError("cannot build a manifest without candles")
    symbols = {candle.symbol for candle in candles}
    intervals = {candle.interval for candle in candles}
    if len(symbols) != 1 or len(intervals) != 1:
        raise ValueError("a dataset manifest covers one symbol and interval")
    symbol = next(iter(symbols))
    interval = next(iter(intervals))
    start_time = min(ensure_utc(candle.open_time) for candle in candles)
    end_time = max(ensure_utc(candle.open_time) for candle in candles)
    content_hash = candle_content_hash(candles)
    manifest_id = sha256(
        f"{symbol}|{interval}|{start_time.isoformat()}|{end_time.isoformat()}|{content_hash}".encode()
    ).hexdigest()
    return DatasetManifest(
        manifest_id=manifest_id,
        symbol=symbol,
        interval=interval,
        start_time=start_time,
        end_time=end_time,
        row_count=len(candles),
        content_hash=content_hash,
        fetched_at=ensure_utc(fetched_at),
        source=source,
    )

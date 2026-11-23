"""Past-only Binance candle features (``candle-v1``).

For candle *t* every rolling window ends at *t* and every baseline
(median/MAD, prior-window medians) is computed from candles strictly
before *t*, so future candles can never change a past feature value.
A feature is omitted while its minimum history is unmet; values are
always finite. Snapshots whose contributing window spans a missing or
invalid candle are stored with ``quality_status="degraded"``.
"""

import math
from collections.abc import Sequence
from statistics import median, pstdev

from blockpulse.domain.models import BinanceKline, FeatureSnapshot
from blockpulse.shared.identity import feature_reference
from blockpulse.shared.time import ensure_utc, interval_delta, interval_minutes

CANDLE_FEATURE_VERSION = "candle-v1"
CANDLE_FEATURE_NAMES: tuple[str, ...] = (
    "log_return_1",
    "range_pct",
    "body_pct",
    "realized_vol_24",
    "volume_z_168",
    "quote_volume_z_168",
    "trade_count_z_168",
    "taker_imbalance",
    "avg_trade_size",
    "amihud_24",
    "volume_ratio_24",
    "gap_prev",
)
REALIZED_VOL_WINDOW = 24
AMIHUD_WINDOW = 24
VOLUME_RATIO_WINDOW = 24
Z_BASELINE_WINDOW = 168


def _robust_z(value: float, prior: Sequence[float]) -> float:
    """Signed median/MAD z-score, capped at ±10 when MAD is zero."""

    center = median(prior)
    mad = median([abs(item - center) for item in prior])
    if mad == 0:
        if value == center:
            return 0.0
        return 10.0 if value > center else -10.0
    return (value - center) / (1.4826 * mad)


def build_candle_features(
    candles: Sequence[BinanceKline],
    *,
    interval: str,
    invalid_open_times: frozenset = frozenset(),
    feature_version: str = CANDLE_FEATURE_VERSION,
) -> list[FeatureSnapshot]:
    """Build ``candle-v1`` feature snapshots for sorted stored candles."""

    if not candles:
        return []
    step = interval_delta(interval)
    minutes = interval_minutes(interval)

    by_open: dict = {}
    for candle in candles:
        by_open[ensure_utc(candle.open_time)] = candle
    ordered = [by_open[key] for key in sorted(by_open)]
    opens = [ensure_utc(candle.open_time) for candle in ordered]
    present = set(opens)
    invalid = {ensure_utc(open_time) for open_time in invalid_open_times}
    entity_id = f"{ordered[0].symbol}:{interval}"

    returns: list[float | None] = [None]
    for index in range(1, len(ordered)):
        previous = ordered[index - 1]
        current = ordered[index]
        if (
            opens[index] - opens[index - 1] == step
            and previous.close_price > 0
            and current.close_price > 0
        ):
            returns.append(math.log(current.close_price / previous.close_price))
        else:
            returns.append(None)

    def window_has_gap(first_open, last_open) -> bool:
        cursor = first_open
        while cursor <= last_open:
            if cursor not in present:
                return True
            cursor += step
        return False

    def is_degraded(contributor_indexes) -> bool:
        if any(opens[index] in invalid for index in contributor_indexes):
            return True
        first_open = opens[contributor_indexes[0]]
        last_open = opens[contributor_indexes[-1]]
        return window_has_gap(first_open, last_open)

    def source_ids(indexes) -> list[str]:
        return [
            f"{ordered[index].symbol}:{interval}:{opens[index].isoformat()}" for index in indexes
        ]

    features: list[FeatureSnapshot] = []

    def emit(index: int, name: str, value: float, contributors, *, degraded: bool) -> None:
        measured_at = opens[index]
        features.append(
            FeatureSnapshot(
                feature_id=feature_reference(
                    name, feature_version, entity_id, measured_at.isoformat(), minutes
                ),
                feature_name=name,
                feature_version=feature_version,
                entity_type="market",
                entity_id=entity_id,
                chain_id=0,
                measured_at=measured_at,
                window_minutes=minutes,
                value=float(value),
                source_observation_ids=source_ids(contributors),
                quality_status="degraded" if degraded else "valid",
            )
        )

    for index, candle in enumerate(ordered):
        own_invalid = opens[index] in invalid
        if returns[index] is not None:
            emit(
                index,
                "log_return_1",
                returns[index],
                [index - 1, index],
                degraded=own_invalid,
            )
        if candle.close_price > 0:
            emit(
                index,
                "range_pct",
                (candle.high_price - candle.low_price) / candle.close_price,
                [index],
                degraded=own_invalid,
            )
            emit(
                index,
                "body_pct",
                (candle.close_price - candle.open_price) / candle.close_price,
                [index],
                degraded=own_invalid,
            )
        if index >= AMIHUD_WINDOW:
            window = returns[index - AMIHUD_WINDOW + 1 : index + 1]
            contributors = list(range(index - AMIHUD_WINDOW, index + 1))
            if all(item is not None for item in window):
                emit(
                    index,
                    "realized_vol_24",
                    pstdev([item for item in window if item is not None]),
                    contributors,
                    degraded=is_degraded(contributors),
                )
                quotes = [
                    ordered[j].quote_volume
                    for j in range(index - AMIHUD_WINDOW + 1, index + 1)
                ]
                if all(quote > 0 for quote in quotes):
                    amihud = median(
                        [
                            abs(item) / quote
                            for item, quote in zip(window, quotes, strict=True)
                            if item is not None
                        ]
                    )
                    emit(
                        index,
                        "amihud_24",
                        amihud,
                        contributors,
                        degraded=is_degraded(contributors),
                    )
        if index >= Z_BASELINE_WINDOW:
            contributors = [*range(index - Z_BASELINE_WINDOW, index), index]
            degraded = is_degraded(contributors)
            prior_volumes = [ordered[j].volume for j in range(index - Z_BASELINE_WINDOW, index)]
            emit(
                index,
                "volume_z_168",
                _robust_z(candle.volume, prior_volumes),
                contributors,
                degraded=degraded,
            )
            prior_quotes = [
                ordered[j].quote_volume for j in range(index - Z_BASELINE_WINDOW, index)
            ]
            emit(
                index,
                "quote_volume_z_168",
                _robust_z(candle.quote_volume, prior_quotes),
                contributors,
                degraded=degraded,
            )
            prior_trades = [
                float(ordered[j].trade_count) for j in range(index - Z_BASELINE_WINDOW, index)
            ]
            emit(
                index,
                "trade_count_z_168",
                _robust_z(float(candle.trade_count), prior_trades),
                contributors,
                degraded=degraded,
            )
        if candle.volume > 0:
            imbalance = (2 * candle.taker_buy_volume - candle.volume) / candle.volume
            emit(index, "taker_imbalance", imbalance, [index], degraded=own_invalid)
        else:
            emit(index, "taker_imbalance", 0.0, [index], degraded=True)
        if candle.trade_count > 0:
            emit(
                index,
                "avg_trade_size",
                candle.volume / candle.trade_count,
                [index],
                degraded=own_invalid,
            )
        else:
            emit(index, "avg_trade_size", 0.0, [index], degraded=True)
        if index >= VOLUME_RATIO_WINDOW:
            contributors = [*range(index - VOLUME_RATIO_WINDOW, index), index]
            prior_volumes = [ordered[j].volume for j in range(index - VOLUME_RATIO_WINDOW, index)]
            baseline = median(prior_volumes)
            if baseline > 0:
                emit(
                    index,
                    "volume_ratio_24",
                    candle.volume / baseline,
                    contributors,
                    degraded=is_degraded(contributors),
                )
        gap_prev = index == 0 or opens[index] - opens[index - 1] != step
        emit(
            index,
            "gap_prev",
            1.0 if gap_prev else 0.0,
            [index],
            degraded=index == 0 or own_invalid,
        )
    return features

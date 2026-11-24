"""Real-data evaluation utilities: dataset fingerprints and manifests.

Evaluation reads stored real Binance candles only. Nothing in this module
generates candles; the fingerprint pins exactly which real rows a result
was computed from so runs are reproducible against a known dataset.
"""

import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from blockpulse.chain_health.application.vectorization import build_feature_vectors
from blockpulse.domain.models import (
    AnomalyScore,
    BinanceKline,
    DatasetManifest,
    FeatureSnapshot,
)
from blockpulse.market_data.application.detection import (
    incident_triggered,
    score_multivariate,
    score_univariate,
)
from blockpulse.market_data.application.events import EventStudyResult
from blockpulse.market_data.application.features import CANDLE_FEATURE_NAMES
from blockpulse.shared.time import ensure_utc, interval_delta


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


@dataclass(frozen=True, slots=True)
class EvaluationFold:
    """One expanding-window walk-forward fold over real timestamps."""

    index: int
    train_start: datetime
    train_end: datetime
    calibration_start: datetime
    calibration_end: datetime
    embargo_start: datetime
    test_start: datetime
    test_end: datetime


def generate_folds(
    timestamps: Sequence[datetime],
    *,
    train_candles: int,
    calibration_candles: int,
    test_candles: int,
    embargo_candles: int = 168,
) -> list[EvaluationFold]:
    """Generate expanding folds: train | calibration | embargo | test.

    Test blocks are consecutive; each subsequent fold expands the training
    history. Returns an empty list when the series cannot fill one fold.
    """

    if train_candles < 2 or calibration_candles < 1 or test_candles < 1:
        raise ValueError("fold candle counts must be positive (train >= 2)")
    if embargo_candles < 0:
        raise ValueError("embargo_candles must be non-negative")
    ordered = sorted({ensure_utc(t) for t in timestamps})
    first_test = train_candles + calibration_candles + embargo_candles
    folds: list[EvaluationFold] = []
    cursor = first_test
    while cursor < len(ordered):
        calibration_end_pos = cursor - embargo_candles
        calibration_start_pos = calibration_end_pos - calibration_candles
        test_end_pos = min(cursor + test_candles, len(ordered))
        folds.append(
            EvaluationFold(
                index=len(folds),
                train_start=ordered[0],
                train_end=ordered[calibration_start_pos - 1],
                calibration_start=ordered[calibration_start_pos],
                calibration_end=ordered[calibration_end_pos - 1],
                embargo_start=ordered[calibration_end_pos],
                test_start=ordered[cursor],
                test_end=ordered[test_end_pos - 1],
            )
        )
        cursor = test_end_pos
    return folds


@dataclass(frozen=True, slots=True)
class FoldMetrics:
    """Label-free metrics for one walk-forward test fold."""

    fold_index: int
    test_start: datetime
    test_end: datetime
    candles_scored: int
    alerts: int
    alerts_per_day: float
    l2_fire_timestamps: int
    l3_exceedances: int
    empirical_p_rate: float | None
    alert_timestamps: tuple[datetime, ...]


def evaluate_fold(
    fold: EvaluationFold,
    features: Sequence[FeatureSnapshot],
    *,
    interval: str,
    alpha: float = 0.01,
    contamination: float = 0.01,
) -> FoldMetrics:
    """Score one fold's test block with the operational ensemble policy.

    Training/calibration strictly precede the embargo boundary, so no
    test-block information leaks into fitting or calibration. Alert counts
    use the shared ``incident_triggered`` predicate; because candles have
    no ground-truth labels these are operating rates, not accuracy.
    """

    step = interval_delta(interval)
    ordered = sorted(features, key=lambda f: (ensure_utc(f.measured_at), f.feature_name))
    history = [f for f in ordered if ensure_utc(f.measured_at) < fold.test_start]
    current = [
        f for f in ordered if fold.test_start <= ensure_utc(f.measured_at) <= fold.test_end
    ]
    scores: list[AnomalyScore] = score_univariate(history, current)

    vectors = build_feature_vectors(ordered, CANDLE_FEATURE_NAMES)
    train_vectors = [v for v in vectors if ensure_utc(v.measured_at) < fold.calibration_start]
    calibration_vectors = [
        v
        for v in vectors
        if fold.calibration_start <= ensure_utc(v.measured_at) <= fold.calibration_end
    ]
    test_vectors = [
        v for v in vectors if fold.test_start <= ensure_utc(v.measured_at) <= fold.test_end
    ]
    p_values: dict[datetime, float] = {}
    if len(train_vectors) >= 2 and calibration_vectors and test_vectors:
        multivariate = score_multivariate(
            train_vectors,
            calibration_vectors,
            test_vectors,
            alpha=alpha,
            contamination=contamination,
        )
        scores.extend(multivariate.scores)
        p_values = multivariate.p_values

    by_time: dict[datetime, list[AnomalyScore]] = defaultdict(list)
    for score in scores:
        by_time[ensure_utc(score.detected_at)].append(score)
    alert_times = tuple(
        detected_at
        for detected_at in sorted(by_time)
        if incident_triggered(by_time[detected_at]) is not None
    )
    scored_times = {ensure_utc(f.measured_at) for f in current}
    span_seconds = (fold.test_end - fold.test_start + step).total_seconds()
    days = max(span_seconds / 86_400, 1e-9)
    return FoldMetrics(
        fold_index=fold.index,
        test_start=fold.test_start,
        test_end=fold.test_end,
        candles_scored=len(scored_times),
        alerts=len(alert_times),
        alerts_per_day=len(alert_times) / days,
        l2_fire_timestamps=sum(
            1
            for rows in by_time.values()
            if any(r.detector_name != "isolation_forest" for r in rows)
        ),
        l3_exceedances=sum(1 for p in p_values.values() if p <= alpha),
        empirical_p_rate=(
            sum(1 for p in p_values.values() if p <= alpha) / len(p_values)
            if p_values
            else None
        ),
        alert_timestamps=alert_times,
    )


@dataclass(frozen=True, slots=True)
class SymbolEvaluation:
    """Everything one symbol's evaluation run measured."""

    manifest_id: str
    content_hash: str
    row_count: int
    chosen_alpha: float
    sweep: tuple[tuple[float, float], ...]
    folds: tuple[FoldMetrics, ...]
    events: tuple[EventStudyResult, ...]
    drift_significant: int
    drift_features: int = 0


def render_results_report(
    results: Sequence[tuple[str, SymbolEvaluation]],
    *,
    interval: str,
    generated_at: datetime,
) -> str:
    """Render the markdown RESULTS report from measured symbol evaluations."""

    lines = [
        "# BlockPulse evaluation results (real data)",
        "",
        f"Generated: {ensure_utc(generated_at).isoformat()}",
        "",
        "> Computed from stored real Binance candles only. Alert counts are "
        "operating rates on unlabeled data, **not accuracy**; the known-event "
        "study is a retrospective weak-label sanity check. No synthetic or "
        "injected candles are used anywhere in this evaluation.",
        "",
    ]
    for symbol, evaluation in results:
        lines += [
            f"## {symbol} ({interval})",
            "",
            f"- Manifest: `{evaluation.manifest_id}`",
            f"- Content hash: `{evaluation.content_hash}`",
            f"- Real candles: {evaluation.row_count}",
            f"- Chosen alpha: {evaluation.chosen_alpha}",
            f"- Drift: {evaluation.drift_significant} of {evaluation.drift_features} "
            "features significant (PSI >= 0.25) in the final window",
            "",
        ]
        if evaluation.sweep:
            lines += [
                "### Alpha sweep (validation folds, alerts/day)",
                "",
                "| alpha | validation alerts/day |",
                "|---:|---:|",
            ]
            lines += [
                f"| {alpha} | {per_day:.2f} |" for alpha, per_day in evaluation.sweep
            ]
            lines.append("")
        lines += [
            "### Walk-forward folds",
            "",
            "| fold | test_start | test_end | candles | alerts | alerts/day | "
            "L3 exceedances | empirical P(p<=alpha) |",
            "|---:|---|---|---:|---:|---:|---:|---:|",
        ]
        for fold in evaluation.folds:
            rate = (
                "n/a"
                if fold.empirical_p_rate is None
                else f"{fold.empirical_p_rate:.3f}"
            )
            lines.append(
                f"| {fold.fold_index} | {fold.test_start.isoformat()} | "
                f"{fold.test_end.isoformat()} | {fold.candles_scored} | {fold.alerts} | "
                f"{fold.alerts_per_day:.2f} | {fold.l3_exceedances} | {rate} |"
            )
        lines += [
            "",
            "### Known-event study (weak labels)",
            "",
            "| event | verified_in_data | alert_hit | evidence |",
            "|---|---|---|---|",
        ]
        for event_result in evaluation.events:
            hit = "n/a" if event_result.hit is None else str(event_result.hit).lower()
            lines.append(
                f"| {event_result.event.name} | {str(event_result.verified).lower()} "
                f"| {hit} | {event_result.evidence} |"
            )
        lines.append("")
    return "\n".join(lines)

"""Walk-forward evaluation of the candle detector on real stored data.

Reads only real Binance candles/features already in the database (backfill
with ``blockpulse-backfill-binance`` and build features first). Alpha is
selected on validation folds by an alerts/day budget; the final test fold
is then reported untouched. No synthetic candles are generated anywhere.
"""

import argparse
import asyncio
import json
from bisect import bisect_left, bisect_right
from datetime import UTC, date, datetime, timedelta

from blockpulse.infrastructure.config.settings import get_settings
from blockpulse.infrastructure.database.repositories import (
    BinanceKlineRepository,
    Database,
    DatasetManifestRepository,
    DriftReportRepository,
    FeatureRepository,
)
from blockpulse.market_data.application.drift import compute_feature_drift
from blockpulse.market_data.application.evaluation import (
    SymbolEvaluation,
    build_manifest,
    evaluate_fold,
    evaluate_fold_sweep,
    generate_folds,
)
from blockpulse.market_data.application.events import study_known_events
from blockpulse.shared.time import ensure_utc, interval_delta

ALPHA_SWEEP = (0.001, 0.005, 0.01, 0.025, 0.05)
ALERT_BUDGET_PER_DAY = 2.0
TEST_BLOCK_DAYS = 30


def _select_alpha(sweep: list[tuple[float, float]]) -> float:
    """Pick the largest alpha within the alerts/day budget (else the smallest)."""

    within_budget = [alpha for alpha, per_day in sweep if per_day <= ALERT_BUDGET_PER_DAY]
    return max(within_budget) if within_budget else sweep[0][0]


async def _evaluate_symbol(
    session,
    symbol: str,
    interval: str,
    start_time: datetime,
    end_time: datetime,
    *,
    alpha: float | None,
    checked_at: datetime,
) -> SymbolEvaluation | None:
    settings = get_settings()
    candles = await BinanceKlineRepository(session).fetch_range(
        symbol, interval, start_time, end_time
    )
    if not candles:
        print(f"symbol={symbol} interval={interval} skipped=no_real_candles", flush=True)
        return None
    manifest = build_manifest(candles, fetched_at=checked_at)
    await DatasetManifestRepository(session).add(manifest)

    entity_id = f"{symbol}:{interval}"
    features = await FeatureRepository(session).fetch_range(entity_id, start_time, end_time)
    if not features:
        print(
            f"symbol={symbol} interval={interval} skipped=no_features_run_build_features",
            flush=True,
        )
        return None

    step = interval_delta(interval)
    test_candles = max(1, int(timedelta(days=TEST_BLOCK_DAYS) / step))
    timestamps = sorted({ensure_utc(f.measured_at) for f in features})
    folds = generate_folds(
        timestamps,
        train_candles=settings.detector_train_candles,
        calibration_candles=settings.detector_calibration_candles,
        test_candles=test_candles,
        embargo_candles=168,
    )
    if not folds:
        print(
            f"symbol={symbol} interval={interval} skipped=insufficient_history_for_folds",
            flush=True,
        )
        return None

    # Features arrive ascending by measured_at; slice each fold's window
    # instead of rescanning the whole series per fold.
    times = [ensure_utc(f.measured_at) for f in features]

    def _fold_features(fold) -> list:
        lo = bisect_left(times, fold.train_start)
        hi = bisect_right(times, fold.test_end)
        return features[lo:hi]

    print(
        f"[{symbol}] evaluating candles={len(candles)} features={len(features)} "
        f"folds={len(folds)}",
        flush=True,
    )
    sweep: list[tuple[float, float]] = []
    chosen_alpha = alpha
    if chosen_alpha is None:
        # Each validation fold is scored once; alphas are derived from the
        # same p-values, so the sweep never refits a model per alpha.
        validation_folds = folds[:-1] or folds
        totals: dict[float, float] = dict.fromkeys(ALPHA_SWEEP, 0.0)
        for position, fold in enumerate(validation_folds, start=1):
            per_alpha = evaluate_fold_sweep(
                fold, _fold_features(fold), interval=interval, alphas=ALPHA_SWEEP
            )
            for candidate, fold_metrics in per_alpha.items():
                totals[candidate] += fold_metrics.alerts_per_day
            print(
                f"[{symbol}] sweep fold {position}/{len(validation_folds)} "
                f"test_start={fold.test_start.date()} "
                f"alerts@0.01={per_alpha[0.01].alerts}",
                flush=True,
            )
        sweep = [
            (candidate, totals[candidate] / len(validation_folds)) for candidate in ALPHA_SWEEP
        ]
        chosen_alpha = _select_alpha(sweep)
        print(f"[{symbol}] chosen_alpha={chosen_alpha} sweep={sweep}", flush=True)

    metrics_list = []
    for fold in folds:
        fold_metrics = evaluate_fold(
            fold, _fold_features(fold), interval=interval, alpha=chosen_alpha
        )
        metrics_list.append(fold_metrics)
        print(
            f"[{symbol}] fold {fold.index} test_start={fold.test_start.date()} "
            f"alerts={fold_metrics.alerts} alerts_per_day={fold_metrics.alerts_per_day:.2f}",
            flush=True,
        )
    metrics = tuple(metrics_list)
    alert_timestamps = [t for m in metrics for t in m.alert_timestamps]
    events = study_known_events(candles, alert_timestamps)

    reference = [f for f in features if ensure_utc(f.measured_at) < folds[0].test_start]
    test_features = [
        f for f in features if folds[-1].test_start <= ensure_utc(f.measured_at)
    ]
    drift_reports = compute_feature_drift(reference, test_features, computed_at=checked_at)
    drift_repository = DriftReportRepository(session)
    for drift in drift_reports:
        await drift_repository.add(drift)

    test_metrics = metrics[-1]
    print(
        f"symbol={symbol} interval={interval} manifest={manifest.manifest_id[:12]} "
        f"hash={manifest.content_hash[:12]} rows={manifest.row_count} folds={len(folds)} "
        f"alpha={chosen_alpha} test_alerts_per_day={test_metrics.alerts_per_day:.2f} "
        f"drift_significant={sum(1 for d in drift_reports if d.level == 'significant')}",
        flush=True,
    )
    for event_result in events:
        if event_result.verified:
            print(
                f"event={event_result.event.name} verified=True hit={event_result.hit} "
                f"evidence={event_result.evidence}",
                flush=True,
            )
    return SymbolEvaluation(
        manifest_id=manifest.manifest_id,
        content_hash=manifest.content_hash,
        row_count=manifest.row_count,
        chosen_alpha=chosen_alpha,
        sweep=tuple(sweep),
        folds=metrics,
        events=tuple(events),
        drift_significant=sum(1 for d in drift_reports if d.level == "significant"),
        drift_features=len(drift_reports),
    )


async def run(
    symbols: list[str],
    interval: str,
    start_time: datetime,
    end_time: datetime,
    *,
    alpha: float | None = None,
    output_path: str | None = None,
    json_output: str | None = None,
    now: datetime | None = None,
) -> int:
    """Evaluate every symbol and optionally write a RESULTS.md report."""

    interval_delta(interval)
    database = Database(get_settings().database_url)
    await database.create_schema()
    checked_at = ensure_utc(now) if now is not None else datetime.now(UTC)
    try:
        async with database.sessions() as session:
            results = []
            for symbol in symbols:
                evaluated = await _evaluate_symbol(
                    session,
                    symbol.upper(),
                    interval,
                    start_time,
                    end_time,
                    alpha=alpha,
                    checked_at=checked_at,
                )
                if evaluated is not None:
                    results.append((symbol.upper(), evaluated))
        if output_path is not None:
            from blockpulse.market_data.application.evaluation import render_results_report

            report = render_results_report(results, interval=interval, generated_at=checked_at)
            with open(output_path, "w", encoding="utf-8") as handle:
                handle.write(report)
            print(f"wrote={output_path}", flush=True)
        if json_output is not None:
            from blockpulse.market_data.application.evaluation import evaluation_to_dict

            payload = evaluation_to_dict(results, interval=interval, generated_at=checked_at)
            with open(json_output, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, default=str)
            print(f"wrote_json={json_output}", flush=True)
        return 0
    finally:
        await database.close()


def main() -> None:
    settings = get_settings()
    configured = json.loads(settings.binance_symbols_json)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", action="append", dest="symbols")
    parser.add_argument("--interval", default=settings.binance_interval)
    parser.add_argument("--start-date", default="2023-11-18")
    parser.add_argument("--end-date", default=date.today().isoformat())
    parser.add_argument("--alpha", type=float, default=None)
    parser.add_argument("--output", default=None, help="write a RESULTS.md report to this path")
    parser.add_argument("--json-output", default=None, help="write evaluation JSON to this path")
    args = parser.parse_args()
    symbols = args.symbols or configured
    if not symbols or not all(isinstance(symbol, str) and symbol.strip() for symbol in symbols):
        raise ValueError("configure at least one Binance symbol")
    start = datetime.combine(date.fromisoformat(args.start_date), datetime.min.time(), tzinfo=UTC)
    end = datetime.combine(
        date.fromisoformat(args.end_date) + timedelta(days=1), datetime.min.time(), tzinfo=UTC
    )
    raise SystemExit(
        asyncio.run(
            run(
                symbols,
                args.interval,
                start,
                end,
                alpha=args.alpha,
                output_path=args.output,
                json_output=args.json_output,
            )
        )
    )


if __name__ == "__main__":
    main()

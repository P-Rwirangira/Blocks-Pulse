# Phase 5 ML Runbook

## Pipeline

```text
observations/events
  -> quality validation
  -> versioned feature snapshots
  -> aligned feature vectors
  -> deterministic baselines
  -> optional multivariate detector
  -> anomaly scores
  -> evaluation report
```

## Feature contracts

Feature snapshots include a feature name, version, entity, timestamp, window,
value, quality state, and source observation IDs. Required feature names are
aligned into `FeatureVector` rows; incomplete windows are excluded explicitly.

Implemented feature families:

- Legacy RPC health features (`rpc-v1`: error rate, p95 latency, block
  disagreement) from `chain_health.application.features` — retained for the
  removed RPC pipeline; not fed by the active Binance collector.
- Binance candle features (`candle-v1`) from
  `market_data.application.features`, built only for **closed** candles:

  | Feature | Definition | Min. history |
  |---|---|---|
  | `log_return_1` | `ln(close_t / close_{t-1})`, contiguous candles only | 2 |
  | `range_pct`, `body_pct` | `(high-low)/close`, `(close-open)/close` | 1 |
  | `realized_vol_24` | population σ of the last 24 log-returns | 25 candles |
  | `volume_z_168`, `quote_volume_z_168`, `trade_count_z_168` | signed robust (median/MAD) z vs the **prior** 168 candles; ±10 cap when MAD = 0 | 169 |
  | `taker_imbalance` | `(2*taker_buy_volume - volume) / volume` (flow-pressure proxy) | 1 |
  | `avg_trade_size` | `volume / trade_count` | 1 |
  | `amihud_24` | median `|log_return| / quote_volume` over 24 (illiquidity **proxy**, not order-book depth) | 25 |
  | `volume_ratio_24` | `volume_t / median(prior 24 volumes)` | 25 |
  | `gap_prev` | 1.0 when the previous candle is missing/unknown | 1 |

Leakage contract: rolling windows end at candle *t* and every baseline uses
only candles **before** *t*; a feature is omitted until its minimum history
is met, and stored values are always finite. This is enforced by a unit test
asserting that appending future candles never changes past feature values.

Quality contract: before features are built, stored candles pass
`assess_kline_quality` (completeness on the expected candle grid, gap runs,
staleness with a grace interval, OHLC invariants). The report is persisted
in `kline_quality_reports`. A snapshot is stored with
`quality_status="degraded"` when its contributing window spans a missing or
invalid candle (or has a zero denominator); it is omitted only when it is
undefined (e.g. `log_return_1` after a gap).

Build features (or quality-only reports) with:

```bash
blockpulse-build-features --symbol ETHUSDT --interval 1h \
  --start-date 2023-11-18 --end-date 2026-11-18
# quality-only: add --quality-only
```

## Detectors

Detection runs in three layers over closed candles (Phase 3 worker,
`blockpulse-detect` / `blockpulse-detect-loop`):

- **L1 — data integrity:** a failed Phase 2 quality assessment (missing,
  gapped, stale, or invalid candles) creates a *data-quality* incident via
  `IncidentService.open_from_quality`, with the quality report as evidence.
  It is never labelled a market anomaly.
- **L2 — univariate:** `robust_mad` (median/MAD baseline, threshold 3.5) and
  `ewma_change_point` (threshold 3.0) over `candle-v1` feature snapshots,
  scored against same-name history.
- **L3 — multivariate, conformally calibrated:** seeded IsolationForest
  (explicit `contamination=0.01`) over aligned feature vectors. Operationally
  the model is refit each run on the oldest training vectors, calibrated on
  the most recent pre-batch window (split-conformal, finite-sample
  correction), and applied to the batch; the persisted `p_value` is the
  conformal p-value and the row score is `1 - p_value`. Refit-per-run with a
  fixed seed is deterministic; persisted model artifacts/registry are Phase 4
  scope. Exchangeability is approximated by the sliding calibration window —
  read p-values as calibrated ranks against recent history, not guarantees
  under regime shift.

Incident policy (ensemble gate): an anomaly incident is created only when
an L3 exceedance (`p <= alpha`, default `0.01`) and at least one L2 detector
fire on the same candle, **or** an L2 detector fires at critical severity
(robust z ≥ 8) — an extreme univariate breach pages even when the
multivariate model ranks the candle as only moderately unusual. L3-only
exceedances are persisted as scores with their `p_value` but mint no
incident. Incidents deduplicate on the deterministic fingerprint while an
active incident exists (partial unique index on
`incidents.fingerprint` for non-terminal rows); evidence rows are built
with `EvidencePackageBuilder` and stored on the incident.

All anomaly outputs include detector name/version, score, severity, driver names,
feature IDs, quality status, and (for L3) the conformal `p_value`. Scores are
signals for investigation, not proof of malicious activity.

Run detection over a window or continuously (loop keys off the Phase 1
collection watermark and the `detection_cursors` table):

```bash
blockpulse-detect --symbol ETHUSDT --interval 1h \
  --start-date 2026-11-18 --end-date 2026-11-19 --alpha 0.01
blockpulse-detect-loop
```

## Evaluation

Use chronological train, validation, and test partitions. Random splits are not
allowed. Persist precision, recall, false-positive rate, dataset sizes, detector
parameters, feature version, and evaluation run ID.

Before enabling a detector for operator alerts, review false positives, missed
events, detection delay, and behavior under stale or incomplete data.

## Phase 5 completion checklist

- [x] Versioned feature contract and stable source identities
- [x] Binance candle, volume, volatility, and liquidity-proxy feature generation
- [x] Feature snapshot persistence and idempotency
- [x] Aligned multivariate feature vectors
- [x] Robust MAD baseline
- [x] EWMA/change-point baseline
- [x] Seeded Isolation Forest detector
- [x] Persisted anomaly scores
- [x] Time-aware evaluation and model evaluation records
- [x] Detector execution service

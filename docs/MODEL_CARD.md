# BlockPulse Detector Model Card

## Intended use

Operator alerting and investigation support for Binance Spot 1h candles
(ETHUSDT, BTCUSDT): detect data-quality failures (missing/stale/invalid
candles) and unusual market-microstructure behaviour (volume shocks,
volatility regime shifts, illiquidity-proxy spikes), and open deduplicated
incidents with traceable evidence for a human operator.

## Non-uses

- Not a trading signal. Nothing in BlockPulse predicts price direction,
  and no order execution path exists.
- An anomaly score is **not** evidence of manipulation or malicious
  activity. Scores are investigation prompts, never proof.
- Not calibrated for intervals, symbols, or venues other than those
  evaluated. Amihud/taker measures are liquidity **proxies** computed from
  klines, not order-book depth.

## Data

- Source: Binance Spot public REST klines (`data-api.binance.vision`),
  backfilled restartably and stored with raw payloads preserved.
- Evaluation dataset: pinned by a `DatasetManifest` (symbol, interval,
  range, row count, SHA-256 over canonical rows) recorded in
  `docs/RESULTS.md`. Evaluation uses stored real candles only — no
  synthetic or injected data anywhere in the evaluation or demo path.
- Features (`candle-v1`, 12): log return, range/body pct, 24-candle
  realized volatility, robust z-scores (168-candle past-only baselines) for
  volume / quote volume / trade count, taker imbalance, average trade
  size, Amihud-style illiquidity proxy, volume ratio, gap flag. Forming
  candles never produce features.

## Detectors and alert policy

- **L1 integrity:** failed quality assessment → data-quality incident.
- **L2 univariate:** robust MAD (3.5) and EWMA change-point (3.0).
- **L3 multivariate:** IsolationForest (seed 42, contamination 0.01)
  fit on expanding history, split-conformal calibration on the 500
  candles preceding a 168-candle embargo. Incident iff L3 `p <= alpha`
  with an L2 co-fire, or an L2 critical fire (robust z ≥ 8). Alpha is
  selected on validation folds by an alerts/day budget; see
  `docs/RESULTS.md` for the measured sweep and walk-forward operating rates.
- Operational worker refits L3 per run (deterministic seed); no persisted
  model artifact. Evaluation scoring freezes L2 history at each test
  block start, while the operational worker updates it per candle — a
  documented, conservative simplification.

## Calibration caveat

Conformal p-values assume exchangeability between calibration and test
scores. The sliding calibration window approximates this under regime
shift but does not restore a guarantee. Empirical `P(p <= alpha)` per
real test fold is published in `docs/RESULTS.md` — read it before trusting
the nominal alpha.

## Known-event study

Documented historical stress windows are verified against stored data
(returns/volume extremes) before any hit/miss is reported. This is a
retrospective, selection-biased weak-label sanity study — not accuracy.

## Known failure modes

- Single-feature shocks may rank unremarkably in 12-D IsolationForest;
  the critical-L2 bypass exists for exactly this reason.
- Long calm regimes followed by abrupt breaks can miscalibrate both L2
  baselines and the conformal window simultaneously.
- Missing-candle gaps degrade (never silently pass) feature windows that
  span them; detectors trained on degraded vectors are excluded by design.
- Binance API/schema changes surface as quarantined rows, not as alerts —
  check `blockpulse_binance_quarantined_total` after any feed change.

## Measured results

See `docs/RESULTS.md` for the pinned-dataset walk-forward table, alpha
sweep, calibration rates, drift (PSI), and known-event outcomes from the
latest real-data run.

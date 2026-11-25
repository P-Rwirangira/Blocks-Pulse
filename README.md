# BlockPulse

BlockPulse is a Binance Spot market-health, liquidity-proxy, anomaly-detection, and evidence-grounded AI investigation platform.

The current repository begins with the expanded product prototype and the engineering rules that will guide the implementation. The MVP intentionally excludes profitability, trade execution, bridges, and autonomous actions.

## Phase 1 status

The active MVP uses Binance public Spot market data only. It stores normalized candlesticks, preserves the raw API rows, supports restartable historical backfills, and exposes market data for ML, anomaly detection, Grafana, and evidence-grounded AI. The former RPC and Uniswap ingestion code has been removed from the runtime.

```powershell
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
docker compose up -d --build   # postgres, migrate, collector, features, detector, API, Prometheus, Grafana
```

Without Docker, run the same order manually: `blockpulse-migrate`, then
`blockpulse-collect-binance-loop`, `blockpulse-build-features-loop`,
`blockpulse-detect-loop`, `blockpulse-backfill-binance --symbol ETHUSDT
--interval 1h --start-date 2023-11-18` (historical data), and
`uvicorn blockpulse.api:app --reload`. See `docs/PHASE4_RUNBOOK.md` for the
full runtime topology.

Binance public market-data endpoints do not require an API key. Tests use deterministic fixtures and SQLite, so they do not require live market access.

Production or shared environments should run `blockpulse-migrate` before starting
the collector or API. Schema changes belong in `migrations/versions/` and must be
reversible; test databases may continue to use automatic schema creation.

## Binance MVP

Configure symbols in `.env` with `BLOCKPULSE_BINANCE_SYMBOLS_JSON`. The default is
`ETHUSDT` at one-hour resolution. Historical klines are fetched in pages, written
idempotently to `binance_klines`, and can be resumed after interruption:

```powershell
blockpulse-backfill-binance --symbol ETHUSDT --interval 1h --start-date 2023-11-18
blockpulse-collect-binance-loop
```

The API endpoint `/api/v1/markets/ETHUSDT/klines?interval=1h&limit=500` returns
normalized candles with source timestamps and raw evidence. Binance klines provide
open, high, low, close, volume, quote volume, and trade counts; they are not an
on-chain liquidity pool or order-book snapshot.

## Ingestion status

The active ingestion path is Binance-only. It provides retryable collection,
idempotent kline writes, restartable historical backfills, raw source payloads,
readiness checks, structured collection counters, and reversible migrations.

## MVP direction

- Monitor selected Binance Spot symbols such as ETHUSDT and BTCUSDT.
- Track price, volume, volatility, trade-count, and liquidity-proxy behavior.
- Detect stale candles, volume shocks, volatility shifts, and price dislocations.
- Detect unusual behavior with robust baselines and later multivariate models.
- Explain incidents through approved read-only analytical tools and verified evidence.

## Repository guide

- `AGENTS.md` - project-wide contribution rules.
- `docs/CODING_RULES.md` - programming, data, ML, AI, testing, and security practices.
- `docs/ARCHITECTURE_RULES.md` - system boundaries and preferred patterns.
- `docs/SELF_IMPROVING.md` - process for turning failures into durable controls.
- `BlockPulse_Project_Prototype_Expanded.pdf` - full visual product and system blueprint.
- `docs/PHASE5_ML_RUNBOOK.md` - feature, detector, evaluation, and ML operating rules.
- `docs/PHASE7_GRAFANA_RUNBOOK.md` - Prometheus metrics, Grafana dashboards, and local operations.

## Prototype data note

Charts in the prototype are illustrative demo telemetry. They are not live measurements and must be replaced or clearly labelled when the implementation begins.

Phase 2 adds the Binance quality gate and feature store: stored candles are
assessed for completeness, gaps, staleness, and OHLC validity
(`kline_quality_reports`), and past-only `candle-v1` features (log returns,
realized volatility, robust volume/trade-count z-scores, taker imbalance,
and an Amihud-style illiquidity proxy) are persisted with full source-candle
traceability via `blockpulse-build-features`. Phase 3 wires detection to
incidents end-to-end: layered detectors (data-quality rules, robust MAD,
EWMA change-point, and conformally calibrated IsolationForest whose
false-alarm rate is set by an explicit alpha policy) run in
`blockpulse-detect`/`blockpulse-detect-loop`, persist versioned anomaly
scores with p-values, and create deduplicated incidents with evidence.
Phase 4 evaluates that detector on **real backfilled data only**:
walk-forward folds with embargo, alpha selected on validation folds by an
alerts/day budget, a data-verified known-event study, per-feature PSI
drift, and a pinned dataset manifest behind every number in
`docs/RESULTS.md` / `docs/MODEL_CARD.md`.
Phase 5 adds grounded AI investigation: `POST /api/v1/incidents/{id}/investigate`
runs a bounded investigator (deterministic template by default, optional
OpenAI-compatible LLM) over validated read-only database tools; every number
in a claim is verified against cited evidence, quality warnings cap
confidence, root-cause language is rejected, and failures abstain — with a
22-case golden eval set (`docs/ai_eval_cases.json`) guarding the boundary in CI.
Phase 5 now provides the first end-to-end ML foundation: traceable features,
deterministic baselines, a seeded multivariate detector, persisted anomaly scores,
and time-aware evaluation records. Phase 6 now adds deterministic incident
lifecycle, evidence packages, read-only investigation tools, grounded AI
validation, operator APIs, and privacy-safe AI audit records. Phase 7 adds a
Grafana-only observability layer with Prometheus metrics and reproducible local
dashboard provisioning for Binance market data, incidents, ML, and data quality;
no custom frontend is required.

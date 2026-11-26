<!-- Copy to the special username/username repository root README.md -->
<!-- to use as your GitHub profile README. Replace links after deployment. -->

## Patrick Rwirangira — Data / ML / AI Engineer

Building production-style data and ML systems on real data:
streaming ingestion, quality-gated features, calibrated anomaly detection,
and evidence-grounded AI investigations.

### Featured project

**[BlockPulse](https://github.com/P-Rwirangira/Blocks-Pulse)** — Binance
market-health and anomaly-intelligence platform (FastAPI · Postgres ·
scikit-learn · Prometheus/Grafana · Docker).

- Real-data walk-forward evaluation: **35 folds/symbol**, alpha selected by
  alerts/day budget on validation folds, final test fold reported untouched
- Known-event study: **4/4 documented stress events verified in-data and
  detected** (e.g. 2024-08-05 selloff, 2025-10-10 flash crash)
- Conformal-calibrated IsolationForest + robust MAD/EWMA ensemble with
  explicit p-values; PSI drift reporting; dataset manifests pin every result
- Grounded AI investigations: every number in a claim verified against cited
  evidence, root-cause language rejected, abstention over fabrication
- 190+ tests, Postgres migration chain, idempotent watermark pipelines

Live/evidence links:
[Results](https://github.com/P-Rwirangira/Blocks-Pulse/blob/main/docs/RESULTS.md) ·
[Model Card](https://github.com/P-Rwirangira/Blocks-Pulse/blob/main/docs/MODEL_CARD.md) ·
[Showcase guide](https://github.com/P-Rwirangira/Blocks-Pulse/blob/main/docs/SHOWCASE.md) ·
Grafana (local/self-hosted): `docker compose up -d --build`

### Skills demonstrated here

`Python` · `FastAPI` · `PostgreSQL` · `SQLAlchemy/Alembic` · `pandas`
`scikit-learn` · `conformal prediction` · `time-series anomaly detection`
`Docker Compose` · `Prometheus/Grafana` · `LLM tool-use with validation`

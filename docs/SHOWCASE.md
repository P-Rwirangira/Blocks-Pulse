# BlockPulse Showcase Guide

The showcase presents the same real-data system to different audiences:
recruiters (60-second scan), engineers (architecture), data scientists
(EDA + evaluation), and ML/AI engineers (calibration, drift, grounded
investigation). Everything below is free-tier.

## Run the interactive app locally

```bash
python -m pip install -e ".[showcase]"
BLOCKPULSE_API_URL=http://localhost:8000 streamlit run showcase/app.py
```

Tabs: **Market Explorer** (live API candles), **Incident Replay**
(2024-08-05 selloff chart + known-event table), **Evaluation**
(walk-forward folds, calibration, drift from `docs/evaluation.json`),
**Data Quality** (freshness gauge from `/metrics`), **AI Investigation**
(pick an incident, run the grounded investigation endpoint).

## Deploy free on Streamlit Community Cloud

1. Push this repo (already public).
2. At <https://share.streamlit.io>, create an app from
   `P-Rwirangira/Blocks-Pulse`, branch `main`, entry point `showcase/app.py`.
3. Set app secrets if the API requires a key:
   `INVESTIGATION_API_KEY = "..."` (Streamlit Cloud secrets).
4. Set env `BLOCKPULSE_API_URL` to the deployed API base URL (or keep the
   sidebar default and change it there — it's editable in the UI).

Community Cloud limits: ~690 MB–2.7 GB RAM, apps sleep after 12 h without
traffic and wake on visit. The app degrades gracefully when the API is
unreachable (committed charts/JSON still render).

## Regenerate showcase data and charts

Charts and the evaluation export come from the **real** backfilled dataset
(no synthetic data):

```bash
export BLOCKPULSE_DATABASE_URL=sqlite+aiosqlite:////tmp/bp_real.db
blockpulse-migrate
blockpulse-backfill-binance --symbol ETHUSDT --interval 1h --start-date 2023-11-18
blockpulse-backfill-binance --symbol BTCUSDT --interval 1h --start-date 2023-11-18
blockpulse-build-features --symbol ETHUSDT --symbol BTCUSDT --interval 1h --start-date 2023-11-18
blockpulse-evaluate --symbol ETHUSDT --symbol BTCUSDT --interval 1h \
    --start-date 2023-11-18 --json-output docs/evaluation.json
python scripts/make_showcase_charts.py --db /tmp/bp_real.db \
    --eval-json docs/evaluation.json --out docs/assets
```

## Record the demo (2–3 minutes)

1. `docker compose up -d` — show service list + Grafana (no login).
2. Collector logs (`docker compose logs -f blockpulse-collector`) — flushed
   per-cycle lines with watermarks.
3. Grafana incidents dashboard + the incident API response.
4. Streamlit app: Replay tab (annotated Aug-2024 chart), Evaluation tab
   (alerts/day + calibration), AI Investigation tab (run one, show grounded
   claims + unknowns).
5. Close on `docs/RESULTS.md` / `docs/MODEL_CARD.md` highlights and honest
   limitations (weak-label study, refit-per-run detector, alpha budget).

Cut a 5–15 s GIF from the collector→incident sequence for the README hero
(the static replay chart already lives at `docs/assets/incident_replay.png`).

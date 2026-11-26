# Detecting the August 5, 2024 Crash with Calibrated Anomaly Detection on Real Binance Data

*Draft for dev.to / Hashnode — publish after the showcase site is live.*

Most anomaly-detection portfolios inject synthetic spikes and report suspiciously
perfect F1 scores. BlockPulse does the opposite: it is evaluated only on
**real Binance candles** (26,976 hourly bars per symbol, 2023-11-18 →
2026-12-15), with a published dataset-manifest hash pinning exactly which rows
behind every number.

## The system in one paragraph

A watermark-tracked collector upserts klines idempotently (forming candles
refresh, final candles are immutable, malformed rows are quarantined with
reasons). A quality gate checks completeness, gaps, staleness, and OHLC
invariants before past-only features are built: log returns, realized
volatility, robust volume z-scores against the *prior* 168 candles, taker
imbalance, and an Amihud-style illiquidity proxy. Detection is layered —
data-integrity rules, robust MAD, EWMA change-point, and a seeded
IsolationForest whose scores are **conformal-calibrated** against a held-out
window so the alert rate is a policy knob (α), not a vibe. Incidents are
deduplicated by deterministic fingerprint and carry evidence packages; the
AI investigator may only cite numbers that survive validation against that
evidence — otherwise it abstains.

## The replay: August 5, 2024

![Incident replay chart](docs/assets/incident_replay.png)

ETHUSDT fell from ~2,920 to ~2,230 (−9.3% intraday) as the yen carry trade
unwound. The detector fired within the event window on both ETHUSDT and
BTCUSDT — as it did for all four documented stress events in the study
(2024-03-14 reversal, 2025-02-03 tariff plunge, 2025-10-10 flash crash:
−12.3% with 13× volume). Each event was first *verified in the data itself*
(returns/volume extremes computed from stored candles); unverified windows
would have been reported as misses, not quietly dropped.

## Honest operating numbers

Walk-forward evaluation (35 folds/symbol, 168-candle embargo, α chosen on
validation folds by alerts/day budget) lands at **0.75–1.57 alerts/day** across
the α sweep — most alerts come from the critical univariate bypass, which is
exactly why single-feature shocks still page even when a 12-dimensional
IsolationForest ranks them unremarkably. Empirical exceedance rates track the
nominal α loosely (mostly 0.02–0.09 at α=0.05): conformal guarantees assume
exchangeability, and real regimes drift — the calibration plot is published
either way. Drift is real too: 4/12 (ETH) and 6/12 (BTC) features are
significantly shifted (PSI ≥ 0.25) in the final window.

## What I deliberately did not claim

No accuracy (there are no labels), no profitability, no "manipulation
detected" — the AI layer is *forbidden* from root-cause language and must
abstain when evidence is thin. The known-event study is retrospective and
selection-biased; it is a sanity check, not a benchmark.

## Reproduce it

```bash
docker compose up -d --build   # full pipeline, passwordless Grafana/Prometheus
./scripts/demo_replay.sh       # features + detection over the Aug-2024 window
python -m pytest -q            # 200+ tests, deterministic, offline
```

Code, results, and model card: <https://github.com/P-Rwirangira/Blocks-Pulse> ·
Live showcase site: <https://p-rwirangira.github.io/Blocks-Pulse/>

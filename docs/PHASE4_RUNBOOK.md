# Ingestion Operations Runbook

## Startup

Docker Compose runs the full runtime (from the repo root, with `.env`
configured from `.env.example`):

```bash
docker compose up -d --build
```

Services and startup order:

1. `postgres` — database (health-gated).
2. `migrate` — one-shot `blockpulse-migrate`; every worker/API service
   waits for `service_completed_successfully`, so no worker races schema
   creation. (The API image also migrates idempotently on boot.)
3. `blockpulse-collector` (`blockpulse-collect-binance-loop`, metrics :8001)
   — incremental kline collection from the collection watermark.
4. `blockpulse-features` (`blockpulse-build-features-loop`, metrics :8003)
   — builds quality reports + `candle-v1` features for a trailing
   `BLOCKPULSE_FEATURE_BUILD_WINDOW_DAYS` window every
   `BLOCKPULSE_FEATURE_BUILD_INTERVAL_SECONDS`.
5. `blockpulse-detector` (`blockpulse-detect-loop`, metrics :8002) — polls
   the collection watermark every `BLOCKPULSE_DETECTION_POLL_SECONDS` and
   scores newly collected candles.
6. `blockpulse` API (:8000), `prometheus` (:9090, scrapes API + all three
   workers), `grafana` (:3000).

Without Docker, run the same order manually: `blockpulse-migrate`, then
`blockpulse-collect-binance-loop`, `blockpulse-build-features-loop`,
`blockpulse-detect-loop`, and `uvicorn blockpulse.interfaces.http.app:app`.
Verify `/healthz` and `/readyz` on the API. Backfill historical data with
`blockpulse-backfill-binance` before the first feature build if you need
history beyond the collector bootstrap window.

## Watermark collection semantics

The collector is incremental. For each `(symbol, interval)` it keeps a
watermark in `collection_cursors`: the open time of the last **completely
collected** candle. Each cycle starts fetching at `watermark + interval`, so
a cycle requests only new candles plus the still-forming one — never a
rolling multi-day refetch.

- The watermark is *event time*, never wall-clock time. It advances only to
  candles that were returned by Binance, are complete
  (`open_time + interval <= now`), and were persisted. A missing candle is
  therefore retried next cycle instead of being skipped.
- With no cursor, collection bootstraps from
  `max(now - BLOCKPULSE_BINANCE_BOOTSTRAP_LOOKBACK_DAYS, latest stored candle + interval)`.
- Cycles are capped by `BLOCKPULSE_BINANCE_MAX_PAGES_PER_CYCLE` pages and run
  at most `BLOCKPULSE_BINANCE_MAX_CONCURRENCY` symbols concurrently; a failing
  symbol does not block the others and is reported after the cycle.

## Upsert semantics

Kline writes use a database-level upsert keyed by
`(symbol, interval, open_time)`:

- A stored row collected **before** its candle closed is provisional and is
  refreshed on every later fetch (this is how the forming candle stays current).
- A stored row collected **after** its candle closed is final and is never
  rewritten, even if a later fetch disagrees.
- Because the conflict handling happens in the database, concurrent
  collector/backfill writers cannot lose a batch to a check-then-insert race.

## Quarantine

Rows that fail validation (malformed shape, unparsable numbers/timestamps,
OHLC inconsistencies such as `open` outside `[low, high]`, negative fields,
`close_time <= open_time`) are **not** dropped and do **not** fail the page.
They are stored in `quarantined_klines` with a machine-readable `reason` and
the raw payload (`malformed_row`, `invalid_timestamp`, `invalid_number`,
`invalid_trade_count`, `invalid_close_time`, `invalid_ohlc`, `invalid_value`)
and counted in `blockpulse_binance_quarantined_total{reason}`.

## Freshness and quality signals

- `blockpulse_binance_freshness_lag_seconds{symbol,interval}` — seconds between
  the end of the newest complete candle (`watermark + interval`) and now.
  Alert when lag exceeds roughly two intervals for a symbol.
- `blockpulse_binance_klines_total{symbol,interval}` — candles written
  (inserted or refreshed) per cycle.
- `blockpulse_binance_collection_failures_total` — failed cycles in the loop worker.
- `blockpulse_collection_cycles_total` / `blockpulse_collection_duration_seconds` —
  cycle count and duration (wired in `collect_forever`).

A failed or stale candle must be treated as a data-quality warning, not as
evidence of a market event.

Phase 2 consumes these signals before feature building: stored candles are
assessed by `assess_kline_quality` (completeness on the expected candle
grid, gap runs, staleness beyond a grace interval, OHLC invariants), the
report is persisted in `kline_quality_reports`, and feature snapshots whose
window spans a missing/invalid candle are marked `"degraded"` rather than
silently treated as valid. Build reports/features with
`blockpulse-build-features` (add `--quality-only` for reports alone); see
`docs/PHASE5_ML_RUNBOOK.md` for the `candle-v1` contract.

## Failure handling

- Transport errors, HTTP 429, and HTTP 5xx are retried with bounded
  exponential backoff and jitter (`BLOCKPULSE_BINANCE_MAX_RETRIES`), honouring
  `Retry-After` when Binance sends it. Other 4xx responses fail immediately.
- HTTP 418 (IP ban) is retried only when a `Retry-After` delay is provided;
  otherwise collection fails loudly instead of hammering Binance.
- All timestamps are UTC. Binance epoch milliseconds are converted with
  `datetime.fromtimestamp(ms/1000, tz=UTC)`; naive datetimes read back from
  SQLite are normalized with `ensure_utc` (assumed UTC) — see
  `src/blockpulse/shared/time.py`. CLI `--start-date`/`--end-date` are UTC
  calendar dates interpreted as the half-open window
  `[start 00:00 UTC, end+1d 00:00 UTC)`.
- Backfill writes are idempotent (same upsert path) and can be resumed after
  interruption.
- Migration failures must be fixed before starting workers; do not bypass them with
  manual table edits.

## Phase 1 (ingestion v2) completion gate

- [x] Incremental watermark collection per symbol/interval
- [x] Forming-candle refresh; final candles immutable (DB-level upsert)
- [x] Row-level quarantine with reasons; raw payloads preserved
- [x] Bounded retry/backoff honouring `Retry-After`; 418 ban handling
- [x] Freshness-lag and quarantine metrics + Grafana panels
- [x] UTC-safe time helpers (`ensure_utc`, closed-candle boundary)
- [ ] Run PostgreSQL integration coverage with a dedicated database before release

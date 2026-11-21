# Historical market-data backfill

The active MVP uses Binance Spot klines as its source of truth. On-chain and
Uniswap backfill procedures are no longer part of the project.

## Binance kline backfill

Binance public market data is available without an API key. The backfill stores
one normalized row per `(symbol, interval, open_time)`, preserves the original
JSON array, and resumes from the latest stored candle. Writes go through the
same upsert as the live collector: a still-forming candle is refreshed, a
candle collected after it closed is final and never rewritten, and rows that
fail validation are preserved in `quarantined_klines` with a reason instead of
failing the page. Rerunning a backfill over an already-covered window is
therefore safe and idempotent:

```powershell
blockpulse-backfill-binance --symbol ETHUSDT --interval 1h --start-date 2023-11-18
```

Use additional symbols explicitly or configure them in `.env`:

```powershell
blockpulse-backfill-binance --symbol ETHUSDT --symbol BTCUSDT --interval 1h \
  --start-date 2023-11-18 --end-date 2026-11-18
```

One-hour candles provide a practical three-year ML baseline with approximately
26,000 rows per symbol. Use smaller intervals only when the model requires finer
microstructure detail.

## Operational guidance

- Use one-hour candles for the initial three-year training window.
- Backfill one symbol at a time and monitor Binance response limits.
- Check `binance_klines` row counts and timestamp coverage before training models.
- Keep the original `raw_payload` when exporting or transforming data.
- Use explicit `--end-date` values for reproducible historical datasets.
- Dates are UTC: `--start-date`/`--end-date` select the half-open window
  `[start 00:00 UTC, end+1d 00:00 UTC)`. A newer stored sample does not block
  filling an older requested window (resume uses both earliest/latest stored
  candles).
- After a backfill, inspect `quarantined_klines` for the symbol/interval; a
  nonzero count means Binance returned rows that failed validation and were
  excluded from `binance_klines` on purpose.

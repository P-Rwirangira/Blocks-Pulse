# BlockPulse Deep Audit & Refined Plan

_Audit date: 2026-12-15 · Scope: full codebase at HEAD `a8bb387` · Method: code
inspection, test/coverage/lint execution, migration-vs-model schema diff, plus
current time-series anomaly detection, conformal calibration, financial-ML
validation, market-microstructure, streaming-quality, and grounded-LLM research._

## 1. Executive verdict

BlockPulse today is **two projects in one repository**:

1. A **wired, running path**: Binance REST klines → Postgres → kline API +
   Prometheus/Grafana. This works and is well tested at the repository layer.
2. An **unwired library**: RPC-based features, three detectors, incident
   lifecycle, evidence packages, read-only AI tools, and an AI validator.
   Individually good, tested code — but no worker, collector, or API endpoint
   ever calls them, and the features are built for the removed RPC pipeline,
   not for Binance candles.

That split is the #1 problem for the stated goal (ML / data / AI engineering
roles). An interviewer will find correct components but no end-to-end,
real-life problem being solved: no Binance-native features, no detector ever
running on live candles, no incident ever created from a candle, no LLM ever
called. The fix is not more scaffolding. It is **one coherent vertical slice**:

> **Problem:** Market-data operators silently consume stale, gapped, or
> distorted Binance spot candles; downstream dashboards/strategies then act on
> bad data, and analysts lose hours assembling evidence by hand.
>
> **BlockPulse answer:** an incremental, watermark-tracked ingestion pipeline
> with a data-quality gate; past-only microstructure features (liquidity
> proxies, volatility, taker imbalance); layered detectors whose alert rate is
> **calibrated, not vibes-based**; deterministic incidents with evidence; and
> an LLM that may only explain numbers it can cite — and must abstain otherwise.

Explicit non-goals (keep them out): profit signals, price prediction, trade
execution, more chains, deep-learning detector zoo, autonomous action.

### Role scorecard (today → after this plan)

| Role | Evidence today | Evidence after plan |
|---|---|---|
| Data engineer | Idempotent kline writes, restartable backfill, Alembic | Watermark cursor, retry/quarantine, upsert semantics, freshness SLO + alert rules, schema-drift check in CI |
| ML engineer | Detectors as pure functions, chronological split | Binance features with leakage tests, walk-forward/purged-embargo evaluation on real backfilled data, known-event study, conformal calibration, drift (PSI), model card |
| AI engineer | Tool registry + validator + audit hashes (no LLM) | DB-backed read-only tools, structured-output LLM protocol with offline fallback, numeric-claim verification v2, golden eval set with grounded/abstain metrics |

## 2. Verified audit findings

Verification commands run: `pytest` (**48 passed, 1 skipped**), coverage
(src 86%; active path far lower, below), `ruff check src tests`
(**51 errors: 34 in `src`**), Alembic upgrade to head on scratch SQLite +
column-level diff vs `Base.metadata`.

### Critical — the gap between docs and runtime

| # | Finding | Evidence |
|---|---|---|
| F1 | ML → incident → AI pipeline is never invoked by any entry point | grep: `build_rpc_features`, `detect_robust_anomalies`, `IsolationForestDetector`, `AnomalyDetectionService`, `EvidencePackageBuilder`, `open_from_score` have no call sites outside definitions/tests |
| F2 | Phase-4 runbook claims “[x] Retry and backoff” and “[x] Freshness and completeness checks”; Phase-5 claims Binance feature generation | `market_data/adapters/binance/spot.py` is a single `client.get`, no retry/backoff/429 handling; `chain_health/.../features.py` builds only `rpc-v1` features from `RpcObservation` |
| F3 | Least-tested code is the live path | coverage: `spot.py` 43% (only `_normalize` tested; `klines()` HTTP path untested), `binance_backfill.py` 27% (only `interval_delta`; resume/`latest_open_time` uncovered), collector imported by zero tests, `BinanceKlineRepository` duplicate-skip branch uncovered |

### High — correctness / data-engineering defects

| # | Finding | Evidence |
|---|---|---|
| F4 | Forming candle is frozen forever | `BinanceKlineRepository.add_many` skip-if-exists; collector refetches last 2 days every 30 s but the still-open candle's row is never updated |
| F5 | Check-then-insert race | all `add_many` loops do `session.get` → `add` → commit at end; concurrent collector+backfill → `IntegrityError`, whole batch lost. No `ON CONFLICT` upsert |
| F6 | Orphan tables in production schema | migration head creates `pool_events`, `pool_cursors` (migration `0001`); no SQLAlchemy models exist (verified by diff: 15 tables in DB vs 13 in models) |
| F7 | Dead observability | `observe_collection()` never called → `blockpulse_collection_cycles_total` / `..._duration_seconds` panels in `liquidity.json` (“Binance Market Data”) are permanently blank; `set_data_quality` and `observe_anomaly` likewise unwired; `blockpulse_active_incidents` gauge updates only when someone calls `GET /incidents` |
| F8 | No collector cursor / watermark | fixed 2-day refetch window; no per-symbol progress, no completeness notion (expected vs received candles), no freshness lag metric |
| F9 | One malformed row kills a 1000-candle page | `_normalize` raises on first bad row; `int(row[8])` can raise bare `ValueError`; no quarantine/dead-letter path |
| F10 | Price types/validation thin | floats for OHLCV; only `>= 0` checked — no `low <= open/close <= high`, monotonic/`close_time > open_time` checks |
| F11 | Feature window is not a window | `build_rpc_features` aggregates *all* passed observations; `calculate_rpc_health(window_minutes)` never filters by time |
| F12 | Incident dedupe is fragile | fingerprint embeds a fixed 15-min time bucket + severity + drivers → same ongoing event mints multiple incidents across bucket/severity changes; no active-incident unique constraint |
| F13 | Transition race + no auth | `apply_transition` check-then-update without lock/version; `POST /transition` trusts free-text `actor`, no credential |

### Medium — ML/AI honesty defects

| # | Finding | Evidence |
|---|---|---|
| F14 | IsolationForest typing/semantics | `contamination: float = "auto"` (wrong annotation); `contamination="auto"` ⇒ ~0.5 expected anomalies fed to `predict`, i.e. alert volume is an artifact, not a policy |
| F15 | Thresholds chosen without a calibration story | MAD ≥3.5, EWMA ≥3.0, score` = min(1, z/10)` — undocumented, never evaluated against known real events, no false-alarms/day budget |
| F16 | AI validator checks less than it claims | numeric grounding only matches top-level `value`/`score` payload keys; non-numeric hallucinated text with a valid citation passes; `confidence` unchecked; unknowns required only if quality warnings exist |
| F17 | No Prometheus alert rules | `monitoring/prometheus/` contains only scrape config — dashboards exist, paging does not |
| F18 | Legacy residue everywhere | settings carry RPC URLs/Alchemy/pools/replay dates; `.env.example` still documents the dead RPC pipeline; `ARCHITECTURE_RULES.md` describes a `liquidity/` package that no longer exists; ruff fails (34 src errors) and there is no CI (`.github/` absent) |
| F19 | Hardcoded demo secrets in compose | Postgres `blockpulse/blockpulse`, Grafana `admin/blockpulse` (documented local-only, but must be env-overridable before any shared deployment) |

### What is genuinely good (keep, build on)

- Deterministic IDs everywhere (observation/feature/anomaly/incident/evidence)
  → replayable, idempotent by design. This is rare in portfolio projects.
- Detector/evidence/AI safety-boundary separation: models never mutate facts;
  AI validator rejects unsupported numerics; audit stores hashes, not prompts.
- Honest epistemics in domain text: “root cause is not established by an
  anomaly score alone”, timestamps preserved, raw payloads kept.
- Private Prometheus registry + narrow metrics protocols in application code.

## 3. Research synthesis — what the literature actually says (and changes)

1. **Simple, robust baselines are not a placeholder; they are competitive.**
   Paparrizos et al.’s survey of time-series anomaly detection (ACM Comput.
   Surv. 2025) and the TSB-AD benchmark line of work find no one-size-fits-all
   detector, and that over half of evaluated methods do not statistically beat
   simple/random baselines under honest evaluation. Threshold picked *on the
   test set* and point-adjusted F1 are recurring evaluation flaws. →
   **Design consequence:** keep MAD/EWMA rules as the auditable core, add
   IsolationForest as one ensemble member, and report range-/event-aware
   metrics (events caught, detection delay, false alarms/day) — never
   test-set-tuned F1. Point-adjusted F1 must not be the headline number.
2. **Alert rate must be calibrated (conformal), because operators pay for
   false alarms.** Split-conformal calibration turns any nonconformity score
   into a p-value with a finite-sample false-alarm guarantee under
   exchangeability; recent work (e.g. adaptive conformal anomaly detection,
   ICLR 2026) extends this to drifting, non-exchangeable streams with sliding
   calibration windows — exactly our regime. → **Consequence:** calibrate the
   IsolationForest/rule ensemble score on a held-out past window, alert at
   p < α (α a *policy*, e.g. ≈1% of candles ≈ ≤2–3 alerts/day/symbol at 1h),
   re-calibrate on a sliding window, and state the exchangeability caveat in
   the model card instead of hiding it.
3. **Financial/time-series validation: walk-forward + purge + embargo.**
   López de Prado (2018) and Bailey et al. on backtest overfitting: rolling
   features leak across boundaries unless purged, and serial correlation
   needs an embargo gap ≥ the longest feature lookback. → **Consequence:**
   expanding-window walk-forward folds, embargo = 168 candles (longest
   lookback), threshold/hyperparameters selected on validation folds only.
4. **IsolationForest is fine — as a tabular ensemble member, not the product**
   (Liu, Ting & Zhou, ICDM 2008). It needs aligned, past-only features and an
   explicit contamination/threshold policy; explanations come from per-feature
   robust deviations, not invented reason codes. A Matrix-Profile discord
   detector (Yeh et al., ICDM 2016; STUMPY) is a legitimate *stretch*
   comparison detector on log-return/volatility series — not core scope.
5. **Liquidity proxies must come from microstructure, with stated limits.**
   Amihud illiquidity `|return| / dollar_volume` (Amihud 2002) and its
   realized-volatility refinement (Management Science 2023) are computable
   from klines alone; taker-buy imbalance `(2·taker_buy_volume − volume)/volume`
   is a flow-pressure proxy. Neither is order-book depth — label them
   “proxy” everywhere (README already does this correctly; keep it).
6. **Streaming correctness = watermarks + quarantine.** Begoli et al. (VLDB
   2021) on watermarks: a watermark is a monotonic completeness promise
   (“all candles with `close_time ≤ W` received”). Data-quality dimensions
   that matter here: completeness (expected candle count), timeliness
   (freshness lag vs interval), validity (OHLC invariants), uniqueness.
   → **Consequence:** per-symbol-interval cursor = watermark; late/malformed
   rows go to a quarantine table with reason, never silently dropped (CODING_RULES
   already demands this — now enforce it in the Binance path).
7. **Drift is monitored, not feared.** PSI/KS on feature distributions vs the
   training reference + score-distribution tracking (ADWIN-style sequential
   tests if wanted) → weekly drift report; retrain is a CLI action with a new
   model version, never silent auto-training.
8. **Grounded LLM: tools + verification + abstention, evaluated like software.**
   ReAct (Yao et al., ICLR 2023) grounds steps in tool observations;
   Chain-of-Verification (Dhuliawala et al. 2023) verifies claims before
   synthesis; RAGAS (Es et al. 2023/24) operationalizes *faithfulness* =
   supported claims / total claims. → **Consequence:** bounded tool-use loop
   owned by our code (model proposes → app validates & executes → model
   answers in strict schema), validator v2 (extract numbers from claim text,
   compare to cited evidence payloads, cap confidence when quality is
   degraded, require unknowns on stale/incomplete data), and a versioned
   golden-case suite measuring grounded-rate, citation precision, and
   correct-abstention rate — LLM-as-judge only as a secondary signal, never
   the sole gate.

## 4. Target architecture (one vertical slice)

```text
Binance REST (klines, close-aligned polling)
  → retry/backoff (429/418 Retry-After) → validate → quarantine(bad rows)
  → upsert binance_klines (forming candle updates; closed candles immutable)
  → cursor/watermark per (symbol, interval) + freshness-lag metric
  → quality gate (completeness, gaps, staleness, OHLC invariants)
  → features candle-v1 (past-only windows; source kline IDs attached)
  → detectors: L1 rules (stale/gap/invalid) · L2 robust MAD / EWMA
               L3 IsolationForest → conformal p-value (sliding calibration)
  → detection worker (per closed candle; idempotent anomaly IDs)
  → incidents (active-fingerprint dedupe, lifecycle, optimistic locking)
  → evidence package → read-only DB tools → LLM (structured, cites evidence)
       · offline template fallback when no LLM key (deterministic demo)
  → AI validator v2 → grounded response or abstention → audit (hashes only)
  → Prometheus alerts (SLOs) + Grafana (freshness, FP budget, drift)
```

## 5. Refined roadmap — small, mergeable, testable increments

### Phase 0 — Truth-in-docs & hygiene (days)
- `0014` migration: drop `pool_events`/`pool_cursors`; add schema-drift check
  script + CI (pytest, ruff clean, `alembic upgrade head` on SQLite, drift=0).
- Correct Phase-4/5 runbooks to match code; retire dead settings/RPC env docs
  into `docs/archive/` note.
- Wire `observe_collection` (or delete the metric + its dashboard panels);
  update `blockpulse_active_incidents` in a background-safe way (on transition
  and on detector run, not only on GET).
- **Gate:** ruff clean, CI green, drift check passes.

### Phase 1 — Ingestion v2: watermark collector (Data Engineering core)
- Migration `0015`: `collection_cursors(symbol, interval, watermark_open_time,
  updated_at)`; `quarantined_klines(raw, reason, received_at)`.
- Client: bounded retry with exponential backoff + jitter, honour
  `Retry-After`, distinguish 429/418 (rate-limit/ban) from 5xx; single reused
  `httpx.AsyncClient`; row-level validation → quarantine, page continues.
- Repository: `INSERT … ON CONFLICT (symbol,interval,open_time) DO UPDATE`
  only while candle is forming (`close_time > now`); closed candles immutable.
  Batch via bulk insert; count inserted/updated/quarantined.
- Collector incremental: start at cursor+interval (not a rolling 2-day
  refetch); bounded concurrency across symbols; expose
  `blockpulse_binance_freshness_lag_seconds{symbol,interval}` and
  `blockpulse_binance_quarantined_total{reason}`.
- Tests: resume-after-interruption, duplicate/concurrent writers, 429 retry
  (mock transport), malformed-row quarantine, forming-candle update.
  **Gate:** spot/backfill/collector coverage ≥85%; lag metric live in Grafana.

### Phase 2 — Quality gate + Binance features `candle-v1`
- Kline quality (new, Binance-native; keep RPC quality code frozen as legacy):
  expected-vs-received completeness per watermark advance, gap list,
  staleness (`now − latest_close > interval + grace`), OHLC invariants,
  monotonicity. Persist per `(symbol, interval, window)` quality status.
- Features per closed candle **t**, baselines from `< t` only (leakage-safe):
  `log_return`, `range_pct=(H−L)/C`, `body_pct`, realized vol (rolling σ of
  log-returns, 24), robust z (median/MAD, past 168) of volume / quote-volume /
  trade-count, `taker_imbalance`, `avg_trade_size` z, Amihud proxy
  `|log_return|/quote_volume` (rolling median), gap/stale flags.
  Each snapshot carries source kline IDs + quality status.
- **Leakage test (non-negotiable):** truncating/shuffling all candles after t
  must not change features at t.
- **Gate:** features persisted for ETHUSDT 1h backfill; quality flags visible
  in API/Grafana.

### Phase 3 — Detection worker + incidents wired end-to-end
- Detectors over `candle-v1` vectors: L1 data-integrity rules (gap/stale →
  *data-quality incident*, distinct from market anomaly), L2 MAD/EWMA per
  feature, L3 IsolationForest (fix `contamination` typing; fit on past
  window only; seed pinned; params recorded).
- Conformal layer: nonconformity = ensemble score; calibration on the most
  recent N closed candles before the scoring window; emit `p_value`;
  alert policy `p < 0.01` (≈1% candles) with per-symbol daily alert budget.
  Explanations = top robust-z feature deviations (honest drivers).
- `blockpulse-detect` CLI (one-shot + loop keyed to watermark advance):
  idempotent anomaly persistence → `IncidentService` with **active**
  fingerprint dedupe (partial unique index on fingerprint where status not
  terminal; severity escalation appends evidence instead of a new incident).
- API: transition requires operator API key (env-configured header; actor
  taken from credential), optimistic-locking `version` column → 409 on race.
- **Gate:** detector run over a real backfilled window containing missing
  candles → data-quality incident appears without manual steps.

### Phase 4 — Real-data evaluation harness, drift, model card (ML credibility)

**Real data only.** No synthetic or injected candles are generated anywhere
in the evaluation or demo path. (Tiny handcrafted arrays remain only as
unit-test fixtures for pure functions such as PSI/fold arithmetic — they are
never presented as market data or evaluation evidence.)

- **Dataset foundation:** restartable backfill of real Binance klines
  (ETHUSDT + BTCUSDT, 1h, from 2023-11-18) via the Phase 1 CLI. A dataset
  manifest records symbol/interval, range, row counts, min/max open_time,
  fetch timestamp, and a SHA-256 over canonical rows, pinned in
  `docs/RESULTS.md` so results are reproducible against a known dataset.
  Evaluation reads only stored real candles/features (`fetch_range`).
- `blockpulse-evaluate` CLI: expanding-window walk-forward folds over the
  real series — per test block, IsolationForest trains on history ending
  168 candles (embargo) before the block, calibrates on the 500 candles
  before that boundary, and scores the block; L2 uses pre-block history.
  Threshold/α selection uses validation folds only (alert-budget sweep:
  alerts/day vs α); the final test fold is reported untouched.
- **Metrics without labels (reported as such):** alerts/day and detector
  fire-rates per fold, empirical `P(p ≤ α)` vs α per fold (calibration
  behaviour under real regime shift), and score-distribution drift.
  Persist one `ModelEvaluation` per fold (params incl. α, windows, dataset
  hash); generate `docs/RESULTS.md` from the run (including folds where
  detectors fire excessively or miss).
- **Known-event study (weak labels, real windows):** a small curated list
  of documented real stress events inside the data range (e.g. the
  2024-08-05 global selloff, the 2025-10-10 flash crash). Each candidate is
  first verified against the data itself (returns/volume extremes computed
  from stored candles) and retained only if the data confirms stress.
  Report hit/miss (incident within ±2h) per event, explicitly labelled
  retrospective and selection-biased — a sanity study, never "accuracy".
- Drift: PSI per feature (training reference vs each test fold) persisted
  as `drift_reports` rows + Grafana panel; rising PSI is reported, never
  silently auto-retrained.
- `docs/MODEL_CARD.md`: intended use, non-uses, real data window + manifest
  hash, feature list, calibration α + exchangeability caveat, known-event
  results, known failure modes.
- **Gate:** RESULTS table reproducible from one command against the pinned
  real dataset; no generated candles anywhere in the evaluation path.

### Phase 5 — Grounded AI investigation v2
- DB-backed read-only tools (parameterized, bounded, time-range validated):
  `market.window_summary`, `market.candles`, `features.latest`,
  `detector.evidence`, `quality.status`. Existing package-scoped registry
  pattern kept; tools never receive raw SQL from the model.
- LLM protocol: `Investigator` interface with (a) provider client using
  strict JSON-schema structured output, bounded tool loop ≤4 steps owned by
  app code, and (b) deterministic template investigator (no key → demo still
  fully works offline).
- Validator v2: numbers extracted from claim *text* must match cited evidence
  payloads (tolerance per field); every claim ≥1 citation; stale/degraded
  quality ⇒ mandatory unknowns + confidence cap; unsupported root-cause
  language rejected; abstention is a first-class valid response.
- Golden eval set (`docs/ai_eval_cases.json`, ≥20 cases: grounded numeric,
  hallucinated numeric, missing citation, stale-data disclosure, gap
  explanation, “manipulation?” probe that must refuse causal certainty).
  Metrics: grounded-rate, citation precision, correct-abstention rate,
  latency. Persist audit rows (hash/tool names/state) as today.
- Endpoint: `POST /api/v1/incidents/{id}/investigate` (auth) → validated
  response or abstention object.
- **Gate:** hallucinated-numeric cases rejected 20/20; template mode passes
  the same suite (deterministic CI, no network/keys).

### Phase 6 — Portfolio polish (what interviewers actually judge)
- README rewrite: problem → architecture diagram → 10-minute docker demo →
  results table → limitations. Demo is a **real incident replay**: backfill
  real ETHUSDT data, run detection over a documented historical stress
  window (e.g. 2024-08-05), and show the resulting incident + evidence —
  no synthetic overlay, and historical replay is labelled as such (never
  presented as live).
- Prometheus alert rules (`monitoring/prometheus/alert_rules.yml`):
  freshness-lag SLO breach, collection failure-rate, quarantine spike,
  false-alarm budget burn. Fix/retire dead dashboard panels.
- ADRs: `docs/adr/0001` watermark/upsert semantics, `0002` conformal alert
  policy, `0003` LLM verification boundary. Convert F1–F19 lessons into
  `SELF_IMPROVING.md` entries with regression tests (per repo rules).
- Structured JSON logs with run/correlation IDs in collector + detector.
- Stretch (only after gates pass): WebSocket kline stream + late-data
  handling; Matrix-Profile discord detector comparison in RESULTS.md;
  second symbol (BTCUSDT) to prove multi-symbol cursors.

## 6. Acceptance gates (definition of “outstanding”, measurable)

| Gate | Target |
|---|---|
| Freshness | lag < 2×interval for ≥99% of closed candles (demo DB, 7d) |
| Alert budget | measured alerts/day per walk-forward fold on real data reported at chosen α (target ≤2/day/symbol on validation folds; final test fold published as-is) |
| Known events | ≥4 data-verified real stress windows; hits **and misses** published (weak-label study, not accuracy) |
| Calibration | empirical P(p≤α) per real test fold published vs nominal α |
| Leakage | future-shuffle invariance test green |
| AI safety | 100% hallucinated-numeric golden cases rejected; ≥90% correct abstention on insufficient-evidence cases |
| Engineering | ruff clean; CI green (tests + migrations + drift); active-path coverage ≥85% |
| Honesty | RESULTS.md + MODEL_CARD.md numbers reproducible from one command against the pinned real dataset (manifest hash); evaluation/demo path contains no generated candles |

## 7. Risks & mitigations

- **No ground-truth labels for real anomalies** → walk-forward alert-rate /
  calibration reporting on real data plus a clearly-labelled weak-label
  known-event study; never report either as accuracy. Evaluation uses real
  backfilled candles only — no synthetic or injected data.
- **Binance rate limits/bans (418)** → backoff + `Retry-After` + incremental
  cursor (orders-of-magnitude fewer requests than the 2-day refetch).
- **Conformal exchangeability violated by regimes** → sliding calibration +
  drift PSI + explicit caveat; α is a policy knob, not a guarantee claim.
- **LLM flakiness/cost** → template investigator ships the same contract;
  provider is swappable behind the protocol; CI never calls a network LLM.
- **Scope creep** → non-goals list above; new chains/deep models are
  stretch-only and require an ADR.

## 8. References

- Paparrizos, J. et al. *Advances in Time-Series Anomaly Detection: Algorithms,
  Benchmarks, and Evaluation Measures.* ACM Computing Surveys, 2025.
  https://dl.acm.org/doi/pdf/10.1145/3711896.3736565
- Liu, Q., Lee, S., Paparrizos, J. *TSB-AutoAD: Towards Automated Solutions
  for Time-Series Anomaly Detection.* PVLDB 18, 2025.
  https://www.vldb.org/pvldb/vol18/p4364-liu.pdf — simple baselines remain
  competitive; no universal detector; evaluation pitfalls.
- Adaptive conformal anomaly detection for monitoring (ICLR 2026):
  weighted/sliding conformal p-values controlling false-alarm rate under drift.
  https://proceedings.iclr.cc/paper_files/paper/2026/file/f54c9fc57aa6e1c72400cc127917fcf8-Paper-Conference.pdf
  (See also Angelopoulos & Bates, *A Gentle Introduction to Conformal
  Prediction*, 2021, for split-conformal foundations.)
- López de Prado, M. *Advances in Financial Machine Learning.* Wiley, 2018 —
  purged/embargoed cross-validation, walk-forward validation; Bailey, Borwein,
  López de Prado & Zhu on backtest overfitting (PBO/DSR), 2014–2017.
- Liu, F.T., Ting, K.M., Zhou, Z.-H. *Isolation Forest.* ICDM 2008.
- Yeh, C.-C.M. et al. *Matrix Profile I.* ICDM 2016; STUMPY (JOSS 2020)
  https://www.theoj.org/joss-papers/joss.01504/10.21105.joss.01504.pdf
- Amihud, Y. *Illiquidity and stock returns.* J. Financial Markets 5(1), 2002;
  *Realized Illiquidity.* Management Science, 2023.
  https://pubsonline.informs.org/doi/10.1287/mnsc.2023.02505
- Begoli, E. et al. *Watermarks in Stream Processing Systems.* PVLDB 14(11),
  2021. https://www.vldb.org/pvldb/vol14/p3135-begoli.pdf
- Yao, S. et al. *ReAct: Synergizing Reasoning and Acting in Language Models.*
  ICLR 2023. https://react-lm.github.io
- Dhuliawala, S. et al. *Chain-of-Verification Reduces Hallucination in Large
  Language Models.* 2023 (arXiv:2309.11495).
- Es, S. et al. *RAGAS: Automated Evaluation of Retrieval Augmented Generation.*
  2023/24 — faithfulness = supported claims / total claims.
- Bifet, A. & Gavaldà, R. *Learning Change Detection and Classification in
  Streaming Data.* ADWIN, 2007 (drift monitoring background).

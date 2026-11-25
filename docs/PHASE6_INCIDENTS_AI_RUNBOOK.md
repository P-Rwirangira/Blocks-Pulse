# Phase 6: Incidents and grounded investigation

Phase 6 turns versioned anomaly scores into operator-facing incidents without
making a model score or an LLM response the source of truth.

As of Phase 3, the Binance detector worker (`blockpulse-detect` /
`blockpulse-detect-loop`) creates these incidents automatically from
ensemble-confirmed detector scores (`open_from_score`, deduplicated by
active fingerprint) and creates data-quality incidents from failed kline
quality assessments (`open_from_quality`). Evidence rows are persisted at
creation time via `EvidencePackageBuilder`; the flow below remains the
investigation path on top of those incidents.

## Flow

```text
AnomalyScore
    -> IncidentService.open_from_score()
    -> stable fingerprint and incident projection
    -> EvidencePackageBuilder
    -> bounded read-only tools
    -> optional AIInvestigationResponse
    -> AIResponseValidator
    -> analyst presentation
```

## Incident lifecycle

Incidents are grouped deterministically by market entity, severity, and sorted
drivers. Valid transitions are explicit:

```text
open -> investigating -> acknowledged -> resolved
  |          |              |             
  +-------> suppressed <----+-------------
```

Every accepted transition stores an append-only status-change record with actor,
timestamp, and reason. The API persists the projection and audit event in one
transaction. Resolved incidents cannot be reopened by accident.

## Evidence contract

`EvidencePackage` contains only typed records already selected by the application:
anomaly scores, feature snapshots, quality warnings, detector metadata, and
explicit unknowns. Package and evidence IDs are deterministic, so a replay can
produce the same investigation input.

## AI safety boundary (v2)

`IncidentInvestigationService` builds the evidence package, then runs a
bounded investigator (max 4 tool calls) whose only database access is
through validated read-only tools. It cannot issue SQL or mutate
repositories: tool arguments are pydantic-validated per tool (bounded
windows/limits), and every tool result that carries new numbers is appended
to the package as typed evidence so claims can cite — and be verified
against — it.

Tools: `incident.summary`, `incident.evidence` (package views) and the
database tools `market.window_summary`, `market.candles`, `features.latest`,
`detector.evidence`, `quality.status`.

The validator (`AIResponseValidator`, v2) rejects a response when:

- a claim cites evidence outside the package;
- any standalone number in claim text (dates and unit tokens like `1h`
  excluded; percent forms also match their fraction payload) fails to match
  a numeric value in the cited payloads, including the explicit
  `numeric_value` field;
- root-cause accusation language appears (manipulation/fraud/insider
  trading/proof of/deliberately, …) in claims, summary, or explanations;
- the package has quality warnings and the response either omits unknowns
  or exceeds the confidence cap of 0.5.

A claim-free response is a valid **abstention** only when it states what is
unknown. Accepted responses are marked `grounded=True`; this flag is a
validation result, not a claim that the explanation proves root cause.
Investigation failures (invalid model output, exhausted tool budget,
validation rejection) return an explicit abstention, never a fabricated
answer.

`AIInteractionAudit` stores only a prompt hash, model version, tool names,
latency, validation state, incident ID, and timestamp. Prompt contents and
secrets are not stored. The golden regression set in
`docs/ai_eval_cases.json` (22 cases: grounded, hallucinated-numeric,
root-cause, cap/disclosure, abstention, citation attacks) runs through
`AIValidationEvaluator` in CI via `load_validation_cases`.

## Investigator providers

- **Template investigator (default):** deterministic, offline, no key
  required. Calls `incident.summary`, `detector.evidence`,
  `features.latest`, and `market.window_summary` (±48 h) and composes only
  factual claims with exact payload numbers. This is what CI and the demo
  use.
- **LLM investigator:** OpenAI-compatible chat completions
  (`BLOCKPULSE_AI_API_KEY`, `BLOCKPULSE_AI_MODEL`,
  `BLOCKPULSE_AI_BASE_URL`) with strict JSON output and a bounded tool
  loop owned by our code. Invalid JSON/tool calls degrade to abstention.

## Configuration

- `BLOCKPULSE_AI_API_KEY`, `BLOCKPULSE_AI_MODEL`, `BLOCKPULSE_AI_BASE_URL`
  select the LLM investigator; unset model/key falls back to the template.
- `BLOCKPULSE_INVESTIGATION_API_KEY`: when set, `POST .../investigate`
  requires a matching `X-API-Key` header; unset allows local/dev calls.

## API surface

- `GET /api/v1/incidents?limit=` lists incident projections.
- `GET /api/v1/incidents/{incident_id}` returns one incident detail projection.
- `GET /api/v1/incidents/{incident_id}/evidence` returns typed evidence.
- `GET /api/v1/incidents/{incident_id}/timeline` returns status history.
- `POST /api/v1/incidents/{incident_id}/transition` applies one validated status change.
- `POST /api/v1/incidents/{incident_id}/investigate` runs a grounded investigation and returns the validated response or an explicit abstention (404 for unknown incidents; optional `X-API-Key` auth, see Configuration).

The incident tables are introduced by migration `0009_incidents`; privacy-safe AI
audit records are introduced by migration `0010_ai_interaction_audits`. Both are
included in the test database metadata, and the complete SQLite migration chain
is tested through upgrade, rollback, and re-upgrade.

## Verification

Run `python -m pytest tests -q`. The suite covers deterministic grouping and time
windows, transition rejection, API lifecycle behavior, evidence idempotency,
market-data evidence, package quality warnings, allow-listed tools, unsupported
evidence references, unsupported numerical AI claims, AI audit persistence, and
SQLite migration rollback. Phase 5 adds deterministic coverage for the database
investigation tools (argument bounds, window summaries new numbers), the template
investigator end-to-end (grounded claims + audit row), the LLM investigator's
bounded tool loop against a mock transport (invalid JSON and budget exhaustion
become abstentions), the investigate endpoint's auth behavior, and the 22-case
golden validation set in `docs/ai_eval_cases.json` — all offline, no provider key
required.

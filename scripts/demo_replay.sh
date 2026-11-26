#!/usr/bin/env bash
# Replay the 2024-08-05 selloff through the real pipeline (no synthetic data).
#
# Prerequisites: full backfill + features for history (see docs/SHOWCASE.md),
# or let this script build the replay window itself (slower, still real data).
#
# Usage:
#   BLOCKPULSE_DATABASE_URL=sqlite+aiosqlite:////tmp/bp_real.db ./scripts/demo_replay.sh
#   API_URL=http://localhost:8000 ./scripts/demo_replay.sh --api
set -euo pipefail

export BLOCKPULSE_DATABASE_URL="${BLOCKPULSE_DATABASE_URL:-sqlite+aiosqlite:////tmp/bp_real.db}"
API_URL="${API_URL:-}"

echo "==> Building features for the replay window (2024-08-01..2024-08-07)"
blockpulse-build-features --symbol ETHUSDT --interval 1h \
  --start-date 2024-08-01 --end-date 2024-08-07

echo "==> Detecting over the selloff window (2024-08-04..2024-08-06)"
blockpulse-detect --symbol ETHUSDT --interval 1h \
  --start-date 2024-08-04 --end-date 2024-08-06 --alpha 0.05

if [ "${1:-}" = "--api" ]; then
  INCIDENT_ID="$(curl -s "${API_URL:-http://localhost:8000}/api/v1/incidents?limit=5" \
    | python3 -c "import json,sys; rows=json.load(sys.stdin); print(rows[0]['incident_id'] if rows else '')")"
  if [ -n "$INCIDENT_ID" ]; then
    echo "==> Grounded investigation for $INCIDENT_ID"
    curl -s -X POST "${API_URL:-http://localhost:8000}/api/v1/incidents/$INCIDENT_ID/investigate" | python3 -m json.tool
  else
    echo "No incidents returned by the API (is it pointing at this database?)"
  fi
fi

echo "Done. Replay chart: python scripts/make_showcase_charts.py --db ${BLOCKPULSE_DATABASE_URL##*///}"

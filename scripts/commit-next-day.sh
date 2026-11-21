#!/usr/bin/env bash
# macOS/Linux port of scripts/commit-next-day.ps1.
#
# Creates one commit whose author and committer dates continue the
# sequential prototype history: the latest commit date plus --day-offset
# days (default 1) at a random time of day in the previous commit's
# timezone, capped at the current time. Use --day-offset 0 to sequence
# several commits on the same day.
#
# Usage:
#   ./scripts/commit-next-day.sh -m "docs: Add commit rules" -- path/to/file [...]
#   ./scripts/commit-next-day.sh --message "feat: ..." --day-offset 0 -- path [...]
#
# Options must come before paths. Run from anywhere in the repository;
# paths are interpreted relative to the repository root. Requires bash
# and python3 (or .venv/bin/python) for date arithmetic.
set -euo pipefail

message=""
day_offset=1

while [ $# -gt 0 ]; do
  case "$1" in
    -m|--message)
      [ $# -ge 2 ] || { echo "error: $1 requires a value" >&2; exit 2; }
      message="$2"; shift 2 ;;
    -d|--day-offset)
      [ $# -ge 2 ] || { echo "error: $1 requires a value" >&2; exit 2; }
      day_offset="$2"; shift 2 ;;
    -h|--help)
      sed -n '2,15p' "$0"; exit 0 ;;
    --)
      shift; break ;;
    -*)
      echo "error: unknown option: $1" >&2; exit 2 ;;
    *)
      break ;;
  esac
done
# Remaining "$@" are the paths to stage.

[ -n "$message" ] || { echo "error: -m/--message is required" >&2; exit 2; }
case "$day_offset" in
  0|1) ;;
  *) echo "error: --day-offset must be 0 or 1" >&2; exit 2 ;;
esac

repo_root="$(git rev-parse --show-toplevel 2>/dev/null)" || {
  echo "error: not inside a git repository" >&2; exit 1;
}
cd "$repo_root"

latest_iso="$(git log -1 --format=%aI 2>/dev/null)" || true
[ -n "$latest_iso" ] || {
  echo "error: no previous commit exists; create the initial commit first" >&2; exit 1;
}

python_bin="python3"
[ -x ".venv/bin/python" ] && python_bin=".venv/bin/python"

next_iso="$(LATEST_ISO="$latest_iso" DAY_OFFSET="$day_offset" "$python_bin" - <<'PY'
import os, random
from datetime import datetime, timedelta, timezone

latest = datetime.fromisoformat(os.environ["LATEST_ISO"])
day_offset = int(os.environ["DAY_OFFSET"])
candidate = datetime.combine(
    latest.date() + timedelta(days=day_offset),
    datetime.min.time(),
    tzinfo=latest.tzinfo,
) + timedelta(
    hours=random.randrange(24),
    minutes=random.randrange(60),
    seconds=random.randrange(60),
)
if day_offset == 0:
    # Same-day sequencing: advance 1-90 minutes from the latest commit,
    # capped at the end of that day so same-day commits never spill over.
    candidate = latest + timedelta(seconds=random.randint(60, 5400))
    day_end = datetime.combine(latest.date(), datetime.max.time(), tzinfo=latest.tzinfo)
    if candidate > day_end:
        candidate = day_end
    if candidate <= latest:
        candidate = latest + timedelta(seconds=1)
now = datetime.now(timezone.utc)
if candidate > now:
    candidate = now
print(candidate.isoformat(timespec="seconds"))
PY
)"

if [ $# -gt 0 ]; then
  git add -- "$@"
fi

if git diff --cached --quiet; then
  echo "error: no staged changes found; supply paths or stage changes first" >&2
  exit 1
fi

GIT_AUTHOR_DATE="$next_iso" GIT_COMMITTER_DATE="$next_iso" git commit -m "$message"
echo "committed at $next_iso"

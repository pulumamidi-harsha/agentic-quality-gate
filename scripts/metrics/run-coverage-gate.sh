#!/usr/bin/env bash
# Coverage on New Code: import existing reports (default) or run tests first.
#
# AGENTIC_COVERAGE_RUN (default auto — one command does coverage):
#   auto             run the repo's tests when no report exists or it is stale
#   run              always run the repo's tests with coverage first
#   report           read existing lcov/Istanbul/Cobertura/JaCoCo/Go reports only
#   off              skip the engine
set -euo pipefail
# shellcheck source=../common.sh
source "$(cd "$(dirname "$0")/.." && pwd)/common.sh"
# shellcheck source=engine-health.sh
source "$(cd "$(dirname "$0")" && pwd)/engine-health.sh"

METRICS_DIR="$(cd "$(dirname "$0")" && pwd)"
OUT="${AGENTIC_TMP}/coverage-findings.json"
CHANGED="${AGENTIC_TMP}/pr-changed-files.txt"
LINES="${AGENTIC_TMP}/pr-changed-lines.json"
THRESHOLD="${COVERAGE_THRESHOLD_PCT:-80}"
MODE="${AGENTIC_COVERAGE_RUN:-auto}"

mkdir -p "$AGENTIC_TMP"
echo '[]' > "$OUT"

if [[ "$MODE" == "off" ]]; then
  record_engine "coverage" "skipped" "coverage disabled (coverage_run: off)"
  exit 0
fi

agentic_log "┌─ coverage on new code (mode: ${MODE}) ─┐"

# New-code line map (CI path: filter-pr-diff.sh normally wrote it already)
if [[ ! -f "$LINES" ]]; then
  python3 "${METRICS_DIR}/changed-lines.py" "$LINES" \
    --changed-files "$CHANGED" --base "${GITHUB_BASE_REF:-main}" || true
fi

if [[ "$MODE" == "run" || "$MODE" == "auto" ]]; then
  python3 "${METRICS_DIR}/run-coverage-tests.py" "$(pwd)" "${AGENTIC_TMP}/coverage-run.json" \
    --mode "$MODE" --changed-files "$CHANGED" --tmp "$AGENTIC_TMP" \
    --timeout "${AGENTIC_COVERAGE_TIMEOUT:-900}" || true
fi

set +e
python3 "${METRICS_DIR}/normalize-coverage.py" \
  "$CHANGED" \
  "$OUT" \
  "$THRESHOLD" \
  "$AGENTIC_TMP" \
  "$(pwd)"
RC=$?
set -e
if [[ $RC -ne 0 ]]; then
  write_tooling_finding "coverage" "normalize-coverage exited ${RC}" "$OUT"
  record_engine "coverage" "failed" "normalize-coverage exited ${RC}"
  exit 1
fi
record_engine "coverage" "ok" "coverage findings written"
exit 0

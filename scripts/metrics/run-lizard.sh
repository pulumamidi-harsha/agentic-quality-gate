#!/usr/bin/env bash
# Cyclomatic complexity via Lizard on PR-changed code files.
#
# Installs a pinned lizard into an isolated venv under the user cache
# (same pattern as Semgrep) so macOS PEP 668 / PATH / wrong-python issues
# do not leave "CLI unavailable after install".
set -euo pipefail
# shellcheck source=../common.sh
source "$(cd "$(dirname "$0")/.." && pwd)/common.sh"
# shellcheck source=engine-health.sh
source "$(cd "$(dirname "$0")" && pwd)/engine-health.sh"
# shellcheck source=corp-ca.sh
source "$(cd "$(dirname "$0")" && pwd)/corp-ca.sh"

METRICS_DIR="$(cd "$(dirname "$0")" && pwd)"
LIZARD_VERSION="${LIZARD_VERSION:-1.17.10}"
RAW="${AGENTIC_TMP}/lizard-raw.csv"
OUT="${AGENTIC_TMP}/lizard-findings.json"
LANG_FILE="${AGENTIC_TMP}/metrics-languages.json"
CHANGED="${AGENTIC_TMP}/pr-changed-files.txt"
THRESHOLD="${LIZARD_COMPLEXITY_THRESHOLD:-15}"

# Persistent cache (Cursor / local) — no admin, survives tmp cleans
LIZARD_PREFIX="${AGENTIC_LIZARD_PREFIX:-${HOME}/.cache/agentic-quality-gate/lizard-prefix}"
LIZARD_VENV="${LIZARD_PREFIX}/venv"
LIZARD_BIN="${LIZARD_VENV}/bin/lizard"

mkdir -p "$AGENTIC_TMP"
echo '[]' > "$OUT"

agentic_log "┌─ lizard (complexity) ─┐"
agentic_ensure_corp_ca

CODE_COUNT=$(jq -r '.pr_code_file_count // 0' "$LANG_FILE" 2>/dev/null || echo 0)
if [[ "${CODE_COUNT}" -eq 0 ]]; then
  agentic_log "  No PR code files — skip lizard"
  record_engine "lizard" "skipped" "no PR code files"
  exit 0
fi

lizard_ok() {
  [[ -x "$LIZARD_BIN" ]] || return 1
  "$LIZARD_BIN" --version >/dev/null 2>&1
}

ensure_lizard() {
  if lizard_ok; then
    agentic_log "  Lizard present: $("$LIZARD_BIN" --version 2>/dev/null | head -1)"
    return 0
  fi

  agentic_log "  Installing lizard==${LIZARD_VERSION} into ${LIZARD_VENV}"
  rm -rf "$LIZARD_PREFIX"
  mkdir -p "$LIZARD_PREFIX"

  if ! python3 -m venv "$LIZARD_VENV"; then
    write_tooling_finding "lizard" "venv create failed" "$OUT"
    record_engine "lizard" "failed" "venv create failed"
    return 1
  fi

  # shellcheck disable=SC1091
  source "${LIZARD_VENV}/bin/activate"
  set +e
  pip install --upgrade --quiet pip
  pip install --quiet "lizard==${LIZARD_VERSION}"
  local pip_rc=$?
  set -e
  if [[ $pip_rc -ne 0 ]]; then
    agentic_log "  quiet pip failed — retrying with logs"
    set +e
    pip install "lizard==${LIZARD_VERSION}"
    pip_rc=$?
    set -e
  fi
  deactivate 2>/dev/null || true

  if [[ $pip_rc -ne 0 ]] || ! lizard_ok; then
    write_tooling_finding "lizard" "install failed (pip exit ${pip_rc})" "$OUT"
    record_engine "lizard" "failed" "install failed (pip exit ${pip_rc})"
    return 1
  fi
  agentic_log "  Installed: $("$LIZARD_BIN" --version 2>/dev/null | head -1)"
  return 0
}

if ! ensure_lizard; then
  exit 1
fi

TARGETS_FILE="${AGENTIC_TMP}/lizard-targets.txt"
: > "$TARGETS_FILE"
while IFS= read -r f; do
  [[ -z "$f" || ! -f "$f" ]] && continue
  echo "$f" >> "$TARGETS_FILE"
done < <(jq -r '.pr_code_files[]?' "$LANG_FILE" 2>/dev/null || true)

if [[ ! -s "$TARGETS_FILE" ]]; then
  agentic_log "  No on-disk targets — skip lizard"
  record_engine "lizard" "skipped" "no on-disk targets"
  exit 0
fi
head -n 400 "$TARGETS_FILE" > "${TARGETS_FILE}.trim" && mv "${TARGETS_FILE}.trim" "$TARGETS_FILE"

TARGETS=()
while IFS= read -r f; do
  [[ -n "$f" ]] && TARGETS+=("$f")
done < "$TARGETS_FILE"

set +e
"$LIZARD_BIN" -C 0 --csv "${TARGETS[@]}" > "$RAW" 2>"${AGENTIC_TMP}/lizard-stderr.txt"
RC=$?
set -e

if [[ $RC -ne 0 && ! -s "$RAW" ]]; then
  agentic_log "  ✗ lizard failed (exit ${RC}) with no output"
  write_tooling_finding "lizard" "scan failed (exit ${RC}) with no output" "$OUT"
  record_engine "lizard" "failed" "scan failed (exit ${RC})"
  exit 1
fi
if [[ ! -s "$RAW" ]]; then
  echo '[]' > "$OUT"
  record_engine "lizard" "ok" "no functions reported"
  exit 0
fi

python3 "${METRICS_DIR}/normalize-lizard.py" "$RAW" "$CHANGED" "$OUT" "$THRESHOLD"
record_engine "lizard" "ok" "normalized"
exit 0

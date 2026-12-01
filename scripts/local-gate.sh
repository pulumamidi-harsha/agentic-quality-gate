#!/usr/bin/env bash
# Local / IDE quality gate — same engines as CI, run before opening a PR.
#
# Usage (from an application repo):
#   /path/to/agentic-quality-gate/scripts/local-gate.sh
#   /path/to/agentic-quality-gate/scripts/local-gate.sh --staged
#   /path/to/agentic-quality-gate/scripts/local-gate.sh --base main --strict
#   /path/to/agentic-quality-gate/scripts/local-gate.sh --files src/a.ts src/b.py
#   /path/to/agentic-quality-gate/scripts/local-gate.sh --json
#
# Advisory by default (exit 0). Use --strict to exit 1 on gate fail / scanner fail.
# Coverage on new code is included (see --coverage / --no-coverage). No GitHub API calls.
# Every run also writes a self-contained HTML report outside the repo (see --open).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PIPELINE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=common.sh
source "${SCRIPT_DIR}/common.sh"
# shellcheck source=metrics/engine-health.sh
source "${SCRIPT_DIR}/metrics/engine-health.sh"

STRICT=false
BLOCK_ON_FAIL=false
STAGED=false
JSON_OUT=false
NO_REPORT=false
# auto = open the report in the default browser when a person runs this in a terminal
OPEN_REPORT=auto
OPEN_LAST=false
case "${AGENTIC_OPEN_REPORT:-}" in
  1|true|on) OPEN_REPORT=true ;;
  0|false|off) OPEN_REPORT=false ;;
esac
[[ "${AGENTIC_REPORT:-}" == "off" ]] && NO_REPORT=true
BASE_REF="${GITHUB_BASE_REF:-main}"
FILES=()

usage() {
  cat <<'EOF'
agentic-quality-gate — local / IDE pre-PR checks

Usage:
  local-gate.sh [--base <ref>] [--staged] [--files <path>...] [--coverage[=auto|run]] [--no-coverage] [--strict | --block-on-fail] [--json] [--help]

Options:
  --coverage[=m] Force a test run for coverage. Default (no flag) is auto:
                 run tests only when the report is missing or older than your
                 changes. =run always runs them. =report only reads a report.
  --no-coverage  Skip the coverage engine.
  --strict       Exit 1 on any warning or failure (CI-style).
  --block-on-fail Exit 1 only on real failures (secrets, errors, broken scanners).
                 Warnings are printed but do not block. Used by the pre-push hook.
  --base <ref>   Diff base (default: main). Uses origin/<ref> when available.
  --staged       Only staged files (for pre-commit).
  --files ...    Explicit file list (skips git diff discovery).
  --strict       Exit 1 when gate status is warn/fail or a scanner fails.
  --json         Machine-readable JSON report on stdout.
  --open         Always open the HTML report in your default browser at the end.
  --no-open      Never open the browser (the link is still printed).
  --open-last    Open the HTML report from the last run (no new scan) and exit.
  --no-report    Do not write the HTML report.
                 By default the report opens in your default browser when you run
                 this in a terminal (not in CI, over SSH, with --json, --strict or
                 --block-on-fail). Env: AGENTIC_OPEN_REPORT=0 turns it off.
  --help         Show this help.

HTML report: every run writes one self-contained file outside your repo
(~/.cache/agentic-quality-gate/reports/<repo>-<id>/latest.html) so it is never
committed. The path is printed at the end; refresh the tab after each run.

Run from the application repository root (or any subdirectory of a git work tree).
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --strict) STRICT=true; shift ;;
    --block-on-fail) BLOCK_ON_FAIL=true; shift ;;
    --staged) STAGED=true; shift ;;
    --json) JSON_OUT=true; shift ;;
    --open) OPEN_REPORT=true; shift ;;
    --no-open) OPEN_REPORT=false; shift ;;
    --open-last) OPEN_LAST=true; shift ;;
    --no-report) NO_REPORT=true; shift ;;
    --coverage) export AGENTIC_COVERAGE_RUN=run; shift ;;
    --coverage=*)
      export AGENTIC_COVERAGE_RUN="${1#--coverage=}"
      shift
      ;;
    --no-coverage) export AGENTIC_COVERAGE_RUN=off; shift ;;
    --base)
      BASE_REF="${2:-}"
      [[ -n "$BASE_REF" ]] || { echo "error: --base requires a value" >&2; exit 2; }
      shift 2
      ;;
    --files)
      shift
      while [[ $# -gt 0 && "$1" != --* ]]; do
        FILES+=("$1")
        shift
      done
      ;;
    --help|-h) usage; exit 0 ;;
    *)
      echo "error: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

# Resolve consumer git root
if ! git rev-parse --show-toplevel >/dev/null 2>&1; then
  echo "error: not inside a git repository — cd to your app repo first" >&2
  exit 2
fi
REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

if [[ "$OPEN_LAST" == "true" ]]; then
  exec python3 "${SCRIPT_DIR}/metrics/render-report.py" --repo-root "$REPO_ROOT" --open-existing
fi

export PIPELINE_DIR
export GITHUB_BASE_REF="$BASE_REF"
export AGENTIC_GATE_MODE="${AGENTIC_GATE_MODE:-advisory}"
export AGENTIC_TMP="${AGENTIC_TMP:-${REPO_ROOT}/.agentic-quality-gate/tmp}"
# Persistent tool venvs in user cache (no admin; reused across runs)
export AGENTIC_SEMGREP_PREFIX="${AGENTIC_SEMGREP_PREFIX:-${HOME}/.cache/agentic-quality-gate/semgrep-prefix}"
export AGENTIC_LIZARD_PREFIX="${AGENTIC_LIZARD_PREFIX:-${HOME}/.cache/agentic-quality-gate/lizard-prefix}"
mkdir -p "$AGENTIC_TMP" "$(dirname "$AGENTIC_SEMGREP_PREFIX")" "$(dirname "$AGENTIC_LIZARD_PREFIX")"
# Clean job artifacts only — do not wipe tool caches
find "$AGENTIC_TMP" -mindepth 1 -maxdepth 1 ! -name 'semgrep-prefix' ! -name 'lizard-prefix' -exec rm -rf {} + 2>/dev/null || true
mkdir -p "$AGENTIC_TMP"
echo '{"engines":{},"ok":true,"failed_engines":[]}' > "${AGENTIC_TMP}/engine-status.json"

# TLS: Netskope/Zscaler MITM when present; no-op on plain networks / CI
# shellcheck source=metrics/corp-ca.sh
source "${SCRIPT_DIR}/metrics/corp-ca.sh"
agentic_ensure_corp_ca

CHANGED="${AGENTIC_TMP}/pr-changed-files.txt"
: > "$CHANGED"

ensure_origin_base() {
  local base="$1"
  local origin_base="origin/${base}"
  if ! git rev-parse --verify "$origin_base" >/dev/null 2>&1; then
    git fetch --no-tags --depth=1 origin "${base}:refs/remotes/origin/${base}" 2>/dev/null || true
  fi
}

list_diffs_vs_ref() {
  local ref="$1"
  git diff --name-only --diff-filter=ACMR "${ref}...HEAD" 2>/dev/null || true
  git diff --name-only --diff-filter=ACMR "$ref" 2>/dev/null || true
  git diff --cached --name-only --diff-filter=ACMR "$ref" 2>/dev/null || true
}

keep_existing_paths() {
  local tmp_keep
  tmp_keep="$(mktemp)"
  while IFS= read -r f; do
    [[ -z "$f" || ! -e "$f" ]] && continue
    echo "$f"
  done < "$CHANGED" > "$tmp_keep"
  mv "$tmp_keep" "$CHANGED"
}

write_changed_from_git() {
  local base="$1"
  local origin_base="origin/${base}"
  ensure_origin_base "$base"

  if [[ "$STAGED" == "true" ]]; then
    git diff --cached --name-only --diff-filter=ACMR 2>/dev/null | sort -u > "$CHANGED" || true
  elif git rev-parse --verify "$origin_base" >/dev/null 2>&1; then
    list_diffs_vs_ref "$origin_base" | sort -u > "$CHANGED" || true
  elif git rev-parse --verify "$base" >/dev/null 2>&1; then
    list_diffs_vs_ref "$base" | sort -u > "$CHANGED" || true
  else
    {
      git diff --name-only --diff-filter=ACMR HEAD 2>/dev/null || true
      git diff --cached --name-only --diff-filter=ACMR 2>/dev/null || true
    } | sort -u > "$CHANGED" || true
  fi
  keep_existing_paths
}

if [[ ${#FILES[@]} -gt 0 ]]; then
  for f in "${FILES[@]}"; do
    [[ -e "$f" ]] && echo "$f"
  done | sort -u > "$CHANGED"
else
  write_changed_from_git "$BASE_REF"
fi

COUNT=$(wc -l < "$CHANGED" | tr -d ' ')
agentic_log "═══ Local Quality Gate (pre-PR) ═══"
agentic_log "  Repo:     ${REPO_ROOT}"
agentic_log "  Hub:      ${PIPELINE_DIR}"
agentic_log "  Base:     ${BASE_REF}"
agentic_log "  Mode:     staged=${STAGED} strict=${STRICT}"
agentic_log "  Files:    ${COUNT}"
agentic_log "  Work dir: ${AGENTIC_TMP}"

if [[ "$COUNT" -eq 0 ]]; then
  agentic_log "  No files to scan — nothing to do."
  if [[ "$JSON_OUT" == "true" ]]; then
    echo '{"status":"pass","mode":"advisory","findings":[],"note":"no files"}'
  fi
  exit 0
fi

# New lines denominator for duplication %
NEW_LINES=0
if [[ "$STAGED" == "true" ]]; then
  NEW_LINES=$(git diff --cached --numstat 2>/dev/null | awk '{ add+=$1 } END { print add+0 }' || echo 0)
elif git rev-parse --verify "origin/${BASE_REF}" >/dev/null 2>&1; then
  NEW_LINES=$(git diff --numstat "origin/${BASE_REF}" 2>/dev/null | awk '{ add+=$1 } END { print add+0 }' || echo 0)
elif git rev-parse --verify "${BASE_REF}" >/dev/null 2>&1; then
  # No origin remote (new clone, fork, local-only repo): use the local base branch
  NEW_LINES=$(git diff --numstat "$BASE_REF" 2>/dev/null | awk '{ add+=$1 } END { print add+0 }' || echo 0)
fi
export AGENTIC_FORCE_NEW_LINES="$NEW_LINES"

# Line-level "new code" map for coverage on new code
LINES_ARGS=(--changed-files "$CHANGED" --base "$BASE_REF")
[[ "$STAGED" == "true" ]] && LINES_ARGS+=(--staged)
[[ ${#FILES[@]} -gt 0 ]] && LINES_ARGS+=(--all-lines)
python3 "${SCRIPT_DIR}/metrics/changed-lines.py" "${AGENTIC_TMP}/pr-changed-lines.json" "${LINES_ARGS[@]}" || true

PKG_JSON="${AGENTIC_TMP}/quality-package.json"
# Resolve profile + app override before loading the scan package
# local-gate is invoked from the application repo cwd
REPO_ROOT="$(pwd)"
export REPO_ROOT
python3 "${SCRIPT_DIR}/metrics/resolve-policy.py" \
  "${PIPELINE_DIR}/config/quality-gate.yml" \
  "${PIPELINE_DIR}/config/profiles" \
  "${REPO_ROOT}" \
  "${AGENTIC_TMP}/gate-policy.json"

python3 "${SCRIPT_DIR}/metrics/load-package.py" \
  "${PIPELINE_DIR}/config/quality-gate.yml" \
  "${PIPELINE_DIR}/config/packages" \
  "${PKG_JSON}" \
  "${AGENTIC_TMP}/gate-policy.json"

SEMGREP_ON=$(jq -r '.semgrep_enabled // true' "$PKG_JSON")
DUP_ON=$(jq -r '.duplication // true' "$PKG_JSON")
COMPLEX_ON=$(jq -r '.complexity // true' "$PKG_JSON")

if [[ "$COMPLEX_ON" == "true" ]]; then
  export LIZARD_COMPLEXITY_THRESHOLD
  LIZARD_COMPLEXITY_THRESHOLD=$(jq -r '.complexity_threshold // 15' "$PKG_JSON")
fi
if [[ "$DUP_ON" == "true" ]]; then
  export JSCPD_MAX_PCT_NEW_CODE
  JSCPD_MAX_PCT_NEW_CODE=$(jq -r '.duplication_max_pct // 3' "$PKG_JSON")
fi

run_engine() {
  local name="$1"
  shift
  agentic_log ""
  agentic_log "→ ${name}"
  set +e
  "$@"
  local rc=$?
  set -e
  if [[ $rc -ne 0 ]]; then
    local findings="${AGENTIC_TMP}/${name}-findings.json"
    case "$name" in
      semgrep) findings="${AGENTIC_TMP}/semgrep-findings.json" ;;
      jscpd) findings="${AGENTIC_TMP}/jscpd-findings.json" ;;
      lizard) findings="${AGENTIC_TMP}/lizard-findings.json" ;;
    esac
    if [[ ! -f "$findings" ]] || ! jq -e 'length > 0' "$findings" >/dev/null 2>&1; then
      write_tooling_finding "$name" "engine exited ${rc}" "$findings"
    fi
    if ! jq -e --arg e "$name" '.engines[$e].status == "failed"' \
      "${AGENTIC_TMP}/engine-status.json" >/dev/null 2>&1; then
      record_engine "$name" "failed" "engine exited ${rc}"
    fi
    return "$rc"
  fi
  return 0
}

ENGINE_FAIL=0

if [[ "$SEMGREP_ON" == "true" ]]; then
  run_engine semgrep bash "${SCRIPT_DIR}/run-semgrep.sh" || ENGINE_FAIL=1
else
  echo '[]' > "${AGENTIC_TMP}/semgrep-findings.json"
  bash "${SCRIPT_DIR}/metrics/detect-languages.sh"
  record_engine "semgrep" "skipped" "disabled in package"
fi

if [[ "$DUP_ON" == "true" ]]; then
  run_engine jscpd bash "${SCRIPT_DIR}/run-jscpd.sh" || ENGINE_FAIL=1
else
  echo '[]' > "${AGENTIC_TMP}/jscpd-findings.json"
  record_engine "jscpd" "skipped" "disabled in package"
fi

if [[ "$COMPLEX_ON" == "true" ]]; then
  run_engine lizard bash "${SCRIPT_DIR}/run-lizard.sh" || ENGINE_FAIL=1
else
  echo '[]' > "${AGENTIC_TMP}/lizard-findings.json"
  record_engine "lizard" "skipped" "disabled in package"
fi

# Coverage on new code — same engine as CI. Reads existing reports by default;
# --coverage / coverage_run: run|auto executes the repo's tests first.
COV_ON=$(jq -r '.coverage // true' "$PKG_JSON")
if [[ "$COV_ON" == "true" ]]; then
  export COVERAGE_THRESHOLD_PCT
  COVERAGE_THRESHOLD_PCT=$(jq -r '.coverage_threshold // 80' "$PKG_JSON")
  export AGENTIC_COVERAGE_RUN
  AGENTIC_COVERAGE_RUN="${AGENTIC_COVERAGE_RUN:-$(jq -r '.coverage_run // "auto"' "${AGENTIC_TMP}/gate-policy.json")}"
  export AGENTIC_COVERAGE_COMMAND
  AGENTIC_COVERAGE_COMMAND="${AGENTIC_COVERAGE_COMMAND:-$(jq -r '.coverage_command // ""' "${AGENTIC_TMP}/gate-policy.json")}"
  export AGENTIC_COVERAGE_TIMEOUT
  AGENTIC_COVERAGE_TIMEOUT="${AGENTIC_COVERAGE_TIMEOUT:-$(jq -r '.coverage_timeout // 900' "${AGENTIC_TMP}/gate-policy.json")}"
  export COVERAGE_EXCLUDE
  COVERAGE_EXCLUDE="${COVERAGE_EXCLUDE:-$(jq -r '(.coverage_exclude // []) | join(",")' "${AGENTIC_TMP}/gate-policy.json")}"
  run_engine coverage bash "${SCRIPT_DIR}/metrics/run-coverage-gate.sh" || ENGINE_FAIL=1
else
  echo '[]' > "${AGENTIC_TMP}/coverage-findings.json"
  record_engine "coverage" "skipped" "disabled in package"
fi

set +e
bash "${SCRIPT_DIR}/apply-quality-gate.sh"
GATE_RC=$?
set -e

if engines_failed || [[ "$ENGINE_FAIL" -ne 0 ]]; then
  python3 - "${AGENTIC_TMP}/engine-status.json" "${AGENTIC_TMP}/quality-gate.md" \
    "${AGENTIC_TMP}/gate-result.json" <<'PY'
import json, sys
from pathlib import Path
status_path, md_path, gate_path = sys.argv[1:4]
status = json.loads(Path(status_path).read_text(encoding="utf-8"))
failed = status.get("failed_engines") or []
reasons = [f"- ❌ **Scanner {n} failed to run** — {((status.get('engines') or {}).get(n) or {}).get('reason') or 'unknown'}" for n in failed]
md = Path(md_path)
body = md.read_text(encoding="utf-8") if md.is_file() else ""
block = "#### Scanner failures (fail-closed)\n\n" + "\n".join(reasons) + "\n\n"
if "#### Scanner failures" not in body:
    if "#### Failed conditions" in body:
        body = body.replace("#### Failed conditions", block + "#### Failed conditions", 1)
    else:
        body = block + body
    md.write_text(body, encoding="utf-8")
if Path(gate_path).is_file():
    gate = json.loads(Path(gate_path).read_text(encoding="utf-8"))
    gate["status"] = "fail"
    gate["blocking"] = True
    gate["exit_code"] = 1
    Path(gate_path).write_text(json.dumps(gate, indent=2) + "\n", encoding="utf-8")
PY
fi

REPORT_ARGS=(--tmp "$AGENTIC_TMP")
if [[ "$JSON_OUT" == "true" ]]; then
  REPORT_ARGS+=(--json)
fi
python3 "${SCRIPT_DIR}/metrics/print-local-report.py" "${REPORT_ARGS[@]}"

should_open_report() {
  [[ "$JSON_OUT" == "true" ]] && return 1
  case "$OPEN_REPORT" in
    true) return 0 ;;
    false) return 1 ;;
  esac
  # auto: only for a person at an interactive terminal on their own machine
  [[ -t 1 ]] || return 1
  [[ -n "${CI:-}${GITHUB_ACTIONS:-}${SSH_CONNECTION:-}" ]] && return 1
  [[ "$STRICT" == "true" || "$BLOCK_ON_FAIL" == "true" ]] && return 1
  return 0
}

# Browser report (Sonar-style view). Written outside the repo; never fails the gate.
REPORT_OPENED=false
if [[ "$NO_REPORT" != "true" ]]; then
  HTML_ARGS=(--tmp "$AGENTIC_TMP" --repo-root "$REPO_ROOT" --base "$BASE_REF" --hub "$PIPELINE_DIR")
  [[ "$STAGED" == "true" ]] && HTML_ARGS+=(--staged)
  [[ ${#FILES[@]} -gt 0 ]] && HTML_ARGS+=(--files-mode)
  if should_open_report; then
    HTML_ARGS+=(--open)
    REPORT_OPENED=true
  fi
  REPORT_URI="$(python3 "${SCRIPT_DIR}/metrics/render-report.py" "${HTML_ARGS[@]}" 2>"${AGENTIC_TMP}/report-stderr.txt" || true)"
  if [[ -n "$REPORT_URI" && "$JSON_OUT" != "true" ]]; then
    echo ""
    echo "📄 HTML report: ${REPORT_URI}"
    if [[ "$REPORT_OPENED" == "true" ]]; then
      echo "   Opened in your default browser. Reopen any time with: run-qg --open-last"
    else
      echo "   Open it with: run-qg --open-last   (a file link opens in the editor; this opens your browser)"
    fi
    echo "   It is stored outside your repo, so it is never committed."
  fi
fi

STATUS=$(jq -r '.status // "n/a"' "${AGENTIC_TMP}/gate-result.json" 2>/dev/null || echo n/a)

if engines_failed || [[ "$ENGINE_FAIL" -ne 0 ]]; then
  [[ "$STRICT" == "true" || "$BLOCK_ON_FAIL" == "true" ]] && exit 1
fi
if [[ "$STRICT" == "true" ]]; then
  if [[ "$STATUS" == "fail" || "$STATUS" == "warn" ]]; then
    exit 1
  fi
  exit 0
fi
if [[ "$BLOCK_ON_FAIL" == "true" ]]; then
  # Pre-push default: only real failures block. Warnings (coverage, duplication,
  # complexity) are printed above but never stop the push.
  [[ "$STATUS" == "fail" ]] && exit 1
  exit 0
fi

# Advisory: always green for hooks/IDE unless --strict
exit 0

#!/usr/bin/env bash
# TLS trust for scanners that use Python/OpenSSL (Semgrep, pip, etc.).
#
# On machines with a TLS-intercepting proxy (Netskope, Zscaler, …) Semgrep's
# certifi bundle rejects the proxy's MITM cert → registry packs fail with
# CERTIFICATE_VERIFY_FAILED. System curl often still works because it uses
# the OS trust store.
#
# This helper:
#   1. Keeps any SSL_CERT_FILE / REQUESTS_CA_BUNDLE the user already set
#   2. Else, if a known corporate CA PEM is present, builds
#      certifi/system CAs + corporate CA → cache bundle and exports it
#   3. Else, no-ops (plain internet / CI runners)
#
# Source it (idempotent):  source "$METRICS_DIR/corp-ca.sh" && agentic_ensure_corp_ca

agentic_ensure_corp_ca() {
  # Already configured by the user / prior call
  if [[ -n "${SSL_CERT_FILE:-}" && -f "${SSL_CERT_FILE}" ]]; then
    export REQUESTS_CA_BUNDLE="${REQUESTS_CA_BUNDLE:-${SSL_CERT_FILE}}"
    export CURL_CA_BUNDLE="${CURL_CA_BUNDLE:-${SSL_CERT_FILE}}"
    export NODE_EXTRA_CA_CERTS="${NODE_EXTRA_CA_CERTS:-${SSL_CERT_FILE}}"
    return 0
  fi
  if [[ -n "${REQUESTS_CA_BUNDLE:-}" && -f "${REQUESTS_CA_BUNDLE}" ]]; then
    export SSL_CERT_FILE="${REQUESTS_CA_BUNDLE}"
    export CURL_CA_BUNDLE="${CURL_CA_BUNDLE:-${REQUESTS_CA_BUNDLE}}"
    export NODE_EXTRA_CA_CERTS="${NODE_EXTRA_CA_CERTS:-${REQUESTS_CA_BUNDLE}}"
    return 0
  fi

  local corp=""
  local candidate
  for candidate in \
    "${AGENTIC_CA_FILE:-}" \
    "${OUTBOUND_CA_FILE:-}" \
    "/Library/Application Support/Netskope/STAgent/data/nscacert.pem" \
    "/opt/netskope/nscacert.pem" \
    "/usr/local/share/ca-certificates/netskope.crt" \
    "/usr/local/share/ca-certificates/netskope.pem" \
    "/Library/Application Support/Zscaler/Zscaler CA.pem" \
    "${HOME}/.certs/netskope.pem" \
    "${HOME}/.certs/corporate-ca.pem"
  do
    [[ -n "$candidate" && -f "$candidate" && -s "$candidate" ]] || continue
    corp="$candidate"
    break
  done

  # No corporate CA → leave defaults (CI / home networks)
  if [[ -z "$corp" ]]; then
    return 0
  fi

  local cache_root="${AGENTIC_QUALITY_GATE_CACHE:-${HOME}/.cache/agentic-quality-gate}"
  local bundle="${cache_root}/corp-ca-bundle.pem"
  mkdir -p "$cache_root"

  # Prefer Semgrep venv certifi (same trust store the scanner uses), then
  # whatever python3 is on PATH, then OS bundle. Without Netskope this whole
  # function already returned — so "no corp CA" networks stay untouched.
  local base=""
  local py=""
  for py in \
    "${AGENTIC_SEMGREP_PREFIX:-${HOME}/.cache/agentic-quality-gate/semgrep-prefix}/venv/bin/python3" \
    python3
  do
    [[ -n "$py" ]] || continue
    if [[ "$py" == */* && ! -x "$py" ]]; then
      continue
    fi
    base="$(
      "$py" - <<'PY' 2>/dev/null || true
try:
    import certifi
    print(certifi.where())
except Exception:
    pass
PY
    )"
    if [[ -n "$base" && -f "$base" ]]; then
      break
    fi
    base=""
  done
  if [[ -z "$base" || ! -f "$base" ]]; then
    for candidate in \
      /etc/ssl/cert.pem \
      /etc/ssl/certs/ca-certificates.crt \
      /etc/pki/tls/certs/ca-bundle.crt \
      /etc/ssl/ca-bundle.pem
    do
      if [[ -f "$candidate" && -s "$candidate" ]]; then
        base="$candidate"
        break
      fi
    done
  fi

  # Rebuild when missing or either input is newer
  local need_rebuild=1
  if [[ -f "$bundle" && -s "$bundle" ]]; then
    need_rebuild=0
    if [[ -n "$base" && "$base" -nt "$bundle" ]]; then
      need_rebuild=1
    fi
    if [[ "$corp" -nt "$bundle" ]]; then
      need_rebuild=1
    fi
  fi

  if [[ "$need_rebuild" -eq 1 ]]; then
    {
      if [[ -n "$base" && -f "$base" ]]; then
        cat "$base"
        printf '\n'
      fi
      printf '\n# --- corporate / TLS-intercept CA: %s ---\n' "$corp"
      cat "$corp"
      printf '\n'
    } > "${bundle}.tmp"
    mv "${bundle}.tmp" "$bundle"
    if type agentic_log >/dev/null 2>&1; then
      agentic_log "  TLS: using corporate CA ($(basename "$corp")) → ${bundle}"
    fi
  fi

  export SSL_CERT_FILE="$bundle"
  export REQUESTS_CA_BUNDLE="$bundle"
  export CURL_CA_BUNDLE="$bundle"
  export NODE_EXTRA_CA_CERTS="$bundle"
}

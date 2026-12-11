#!/usr/bin/env bash
# ==============================================================================
# Tactical Edge Gateway - Cross-Domain Transfer Pre-Ingest Validator (M6)
# ==============================================================================
# Verifies Cosign / OpenSSL ECDSA signature, SHA-256 manifest + strict allowlist,
# CycloneDX SBOM integrity, Trivy zero-CRITICAL CVE policy, and git bundle
# validity prior to ingest into airgap-build-factory (high-side) or sandbox VM.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

BUNDLE_DIR="${REPO_ROOT}/dist/cds-bundle"
KEY_DIR="${CDS_KEY_DIR:-${TMPDIR:-/tmp}/tactical-edge-gateway-cds-keys}"
PUBLIC_KEY=""
SIG_BACKEND="${CDS_SIG_BACKEND:-auto}"
EXTRA_ARGS=()

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]
  --bundle-dir DIR     Path to staged CDS bundle (default: dist/cds-bundle)
  --public-key FILE    Path to verification public key (default: auto-detect in KEY_DIR)
  --sig-backend MODE   Verification backend: auto|cosign|openssl (default: auto)
  --promote-dir DIR    Destination directory on PASS
  --audit-log FILE     Append JSONL audit record to FILE
  --max-high-cves N    Optional max HIGH CVE threshold
  --json               Emit JSON verdict
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bundle-dir) BUNDLE_DIR="$2"; shift 2 ;;
    --public-key) PUBLIC_KEY="$2"; shift 2 ;;
    --sig-backend) SIG_BACKEND="$2"; shift 2 ;;
    --promote-dir) EXTRA_ARGS+=(--promote-dir "$2"); shift 2 ;;
    --audit-log) EXTRA_ARGS+=(--audit-log "$2"); shift 2 ;;
    --max-high-cves) EXTRA_ARGS+=(--max-high-cves "$2"); shift 2 ;;
    --json) EXTRA_ARGS+=(--json); shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -z "${PUBLIC_KEY}" ]]; then
  if [[ "${SIG_BACKEND}" == "cosign" ]] || { [[ "${SIG_BACKEND}" == "auto" ]] && command -v cosign >/dev/null 2>&1 && [[ -f "${KEY_DIR}/cosign.pub" ]]; }; then
    PUBLIC_KEY="${KEY_DIR}/cosign.pub"
  elif [[ -f "${KEY_DIR}/cds.pub" ]]; then
    PUBLIC_KEY="${KEY_DIR}/cds.pub"
  else
    PUBLIC_KEY="${KEY_DIR}/cosign.pub"
  fi
fi

PYTHON_BIN="python3"
if [[ -x "${REPO_ROOT}/.venv/bin/python3" ]]; then
  PYTHON_BIN="${REPO_ROOT}/.venv/bin/python3"
fi

exec "${PYTHON_BIN}" "${SCRIPT_DIR}/cds_bundle_tools.py" verify \
  --bundle-dir "${BUNDLE_DIR}" \
  --public-key "${PUBLIC_KEY}" \
  --sig-backend "${SIG_BACKEND}" \
  "${EXTRA_ARGS[@]}"

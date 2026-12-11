#!/usr/bin/env bash
# ==============================================================================
# Tactical Edge Gateway - Kyverno v1.20 CEL STIG & MITRE SAF Evidence Pipeline
# ==============================================================================
# Replaces legacy Lula v1 with Kyverno v1.20 CEL (DISA STIG + offline Cosign)
# validation and emits ISSO-ready MITRE SAF HDF JSON + DISA STIG Viewer .ckl.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

MANIFEST_PATH="${REPO_ROOT}/compliance/kyverno/high-side-gateway-deployment.yaml"
OUT_DIR="${REPO_ROOT}/dist/compliance"
TRIVY_REPORT=""
AUDIT_LOG=""
JUNIT_XML=""
STRICT=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]
  --manifest PATH      Deployment manifest (default: compliance/kyverno/high-side-gateway-deployment.yaml)
  --out-dir DIR        Output evidence directory (default: dist/compliance)
  --trivy-report FILE  Existing Trivy JSON report (runs trivy fs if omitted)
  --audit-log FILE     CDS verification JSONL audit log
  --junit-xml FILE     Headless MAVLink/ROS2 HIL JUnit XML report
  --strict             Require live evidence artifacts (no static fallbacks)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --manifest) MANIFEST_PATH="$2"; shift 2 ;;
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    --trivy-report) TRIVY_REPORT="$2"; shift 2 ;;
    --audit-log) AUDIT_LOG="$2"; shift 2 ;;
    --junit-xml) JUNIT_XML="$2"; shift 2 ;;
    --strict) STRICT=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

PYTHON_BIN="python3"
if [[ -x "${REPO_ROOT}/.venv/bin/python3" ]]; then
  PYTHON_BIN="${REPO_ROOT}/.venv/bin/python3"
fi

mkdir -p "${OUT_DIR}"

if [[ -z "${TRIVY_REPORT}" ]]; then
  TRIVY_REPORT="${OUT_DIR}/trivy-report.json"
  if command -v trivy >/dev/null 2>&1; then
    echo "=== [1/4] Running Trivy filesystem security scan ==="
    trivy fs --quiet --scanners vuln,secret,misconfig \
      --skip-dirs dist --skip-dirs .venv \
      --format json --output "${TRIVY_REPORT}" "${REPO_ROOT}"
  elif [[ "${STRICT}" -eq 1 ]]; then
    echo "FAIL (--strict): trivy CLI is not installed and no --trivy-report given." >&2
    exit 1
  else
    echo "WARN: trivy CLI not installed; skipping local scan." >&2
    TRIVY_REPORT=""
  fi
fi

POLICY_ARG=()
POLICY_REPORT="${OUT_DIR}/kyverno-policyreport.json"
if command -v kubectl >/dev/null 2>&1 && kubectl get policyreport -n high-side -o json > "${POLICY_REPORT}" 2>/dev/null; then
  echo "=== [2/4] Collected live Kyverno PolicyReports from high-side ==="
  POLICY_ARG=(--policy-report "${POLICY_REPORT}")
else
  rm -f "${POLICY_REPORT}"
  echo "=== [2/4] Cluster PolicyReport unavailable; evaluating static Kyverno STIG manifest ==="
fi

EXTRA_ARGS=()
if [[ -n "${TRIVY_REPORT}" && -f "${TRIVY_REPORT}" ]]; then
  EXTRA_ARGS+=(--trivy-report "${TRIVY_REPORT}")
fi
if [[ -n "${AUDIT_LOG}" && -f "${AUDIT_LOG}" ]]; then
  EXTRA_ARGS+=(--audit-log "${AUDIT_LOG}")
fi
if [[ -n "${JUNIT_XML}" && -f "${JUNIT_XML}" ]]; then
  EXTRA_ARGS+=(--junit-xml "${JUNIT_XML}")
fi
if [[ "${STRICT}" -eq 1 ]]; then
  EXTRA_ARGS+=(--strict)
fi

HDF_OUT="${OUT_DIR}/compliance-hdf.json"
CKL_OUT="${OUT_DIR}/disa-stig.ckl"

echo "=== [3/4] Generating MITRE SAF HDF JSON & DISA STIG .ckl XML ==="
"${PYTHON_BIN}" "${SCRIPT_DIR}/compliance_evidence.py" \
  --manifest "${MANIFEST_PATH}" \
  "${POLICY_ARG[@]}" \
  "${EXTRA_ARGS[@]}" \
  --hdf-out "${HDF_OUT}" \
  --ckl-out "${CKL_OUT}"

echo "=== [4/4] Validating HDF JSON & DISA STIG .ckl XML schemas ==="
"${PYTHON_BIN}" - "${HDF_OUT}" "${CKL_OUT}" <<'PY'
import json
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

hdf = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
assert "profiles" in hdf and len(hdf["profiles"][0]["controls"]) >= 4
assert hdf["statistics"]["failed"] == 0, f"Compliance failures: {hdf['statistics']}"

ckl = ET.fromstring(Path(sys.argv[2]).read_text(encoding="utf-8"))
assert ckl.tag == "CHECKLIST"
vulns = ckl.findall(".//VULN/STATUS")
assert len(vulns) >= 4 and all(v.text == "NotAFinding" for v in vulns)
print(
    f"OK: Validated MITRE SAF HDF ({len(hdf['profiles'][0]['controls'])} controls) "
    f"and DISA .ckl ({len(vulns)} NotAFinding)."
)
PY

echo "✅ Kyverno STIG + MITRE SAF compliance evidence verified in: ${OUT_DIR}"

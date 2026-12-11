"""Integration tests for Milestone 7 Kyverno v1.20 CEL STIG & MITRE SAF compliance."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from xml.etree import ElementTree as ET

from scripts.compliance_evidence import evaluate_manifest_stig, generate_compliance_evidence

REPO_ROOT = Path(__file__).parents[2]
HIGH_SIDE_MANIFEST = REPO_ROOT / "compliance" / "kyverno" / "high-side-gateway-deployment.yaml"
VALIDATE_SCRIPT = REPO_ROOT / "scripts" / "validate-kyverno-compliance.sh"


def test_high_side_deployment_passes_kyverno_stig_rules() -> None:
    """Verify the high-side deployment manifest satisfies all Kyverno CEL STIG rules."""
    ok, violations = evaluate_manifest_stig(HIGH_SIDE_MANIFEST)
    assert ok is True, f"Expected manifest to pass STIG checks, got: {violations}"
    assert violations == []


def test_kyverno_stig_evaluator_rejects_bypass_patterns(tmp_path: Path) -> None:
    """Verify negative STIG rules catch :latest, untagged port registries, and init bypasses."""
    bad_latest = tmp_path / "latest.yaml"
    bad_latest.write_text(
        """
apiVersion: v1
kind: Pod
metadata:
  name: bad-latest
spec:
  securityContext:
    runAsNonRoot: true
  containers:
    - name: app
      image: tactical-edge-gateway:latest
      resources:
        limits:
          cpu: 100m
          memory: 64Mi
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
""",
        encoding="utf-8",
    )
    ok, violations = evaluate_manifest_stig(bad_latest)
    assert ok is False
    assert any("pinned tag" in v for v in violations)

    bad_untagged_port = tmp_path / "untagged-port.yaml"
    bad_untagged_port.write_text(
        """
apiVersion: v1
kind: Pod
metadata:
  name: bad-port
spec:
  securityContext:
    runAsNonRoot: true
  containers:
    - name: app
      image: zot-registry.high-side.svc.cluster.local:5000/tactical-edge-gateway
      resources:
        limits:
          cpu: 100m
          memory: 64Mi
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
""",
        encoding="utf-8",
    )
    ok, violations = evaluate_manifest_stig(bad_untagged_port)
    assert ok is False
    assert any("pinned tag" in v for v in violations)

    bad_init = tmp_path / "bad-init.yaml"
    bad_init.write_text(
        """
apiVersion: v1
kind: Pod
metadata:
  name: bad-init
spec:
  securityContext:
    runAsNonRoot: true
  initContainers:
    - name: sneaky-init
      image: busybox:1.36
      securityContext:
        allowPrivilegeEscalation: true
  containers:
    - name: app
      image: busybox:1.36
      resources:
        limits:
          cpu: 100m
          memory: 64Mi
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
""",
        encoding="utf-8",
    )
    ok, violations = evaluate_manifest_stig(bad_init)
    assert ok is False
    assert any("sneaky-init" in v for v in violations)


def test_generate_mitre_saf_hdf_and_disa_ckl_strict(tmp_path: Path) -> None:
    """Verify strict compliance evidence emits valid MITRE SAF HDF JSON and DISA .ckl XML."""
    trivy_json = tmp_path / "trivy-report.json"
    trivy_json.write_text(
        json.dumps({"SchemaVersion": 2, "Results": [{"Target": "repo", "Vulnerabilities": []}]}),
        encoding="utf-8",
    )
    audit_jsonl = tmp_path / "audit.jsonl"
    audit_jsonl.write_text(
        json.dumps({"verdict": "PASS", "checks": {"signature": True}}) + "\n",
        encoding="utf-8",
    )
    junit_xml = tmp_path / "hil-junit.xml"
    junit_xml.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<testsuite name="hil" tests="3" failures="0" errors="0"></testsuite>',
        encoding="utf-8",
    )

    hdf_out = tmp_path / "compliance-hdf.json"
    ckl_out = tmp_path / "disa-stig.ckl"
    controls = generate_compliance_evidence(
        manifest_path=HIGH_SIDE_MANIFEST,
        hdf_out=hdf_out,
        ckl_out=ckl_out,
        trivy_report=trivy_json,
        audit_log=audit_jsonl,
        junit_xml=junit_xml,
        require_live_evidence=True,
    )
    assert len(controls) == 4
    assert all(c.passed for c in controls)

    hdf = json.loads(hdf_out.read_text(encoding="utf-8"))
    assert hdf["statistics"] == {"passed": 4, "failed": 0, "total": 4}
    assert len(hdf["profiles"][0]["controls"]) == 4

    ckl = ET.fromstring(ckl_out.read_text(encoding="utf-8"))
    assert ckl.tag == "CHECKLIST"
    statuses = [el.text for el in ckl.findall(".//VULN/STATUS")]
    assert len(statuses) == 4
    assert all(status == "NotAFinding" for status in statuses)

    # Also verify end-to-end bash wrapper script in strict mode
    script_out = tmp_path / "script-out"
    res = subprocess.run(
        [
            str(VALIDATE_SCRIPT),
            "--manifest",
            str(HIGH_SIDE_MANIFEST),
            "--out-dir",
            str(script_out),
            "--trivy-report",
            str(trivy_json),
            "--audit-log",
            str(audit_jsonl),
            "--junit-xml",
            str(junit_xml),
            "--strict",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (
        res.returncode == 0
    ), f"validate-kyverno-compliance.sh failed:\n{res.stdout}\n{res.stderr}"
    assert (script_out / "compliance-hdf.json").is_file()
    assert (script_out / "disa-stig.ckl").is_file()

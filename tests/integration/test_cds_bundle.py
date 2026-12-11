"""Integration tests for Milestone 6 Low-Side CDS Bundle Export & Verification."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.cds_bundle_tools import verify_cds_bundle

REPO_ROOT = Path(__file__).parents[2]
EXPORT_SCRIPT = REPO_ROOT / "scripts" / "export-cds-bundle.sh"
VERIFY_SCRIPT = REPO_ROOT / "scripts" / "verify-cds-bundle.sh"


def _create_mock_wheelhouse(wheelhouse_dir: Path) -> None:
    """Populate a minimal local wheelhouse so tests never require internet access."""
    wheelhouse_dir.mkdir(parents=True, exist_ok=True)
    (wheelhouse_dir / "pydantic-2.14.4-py3-none-any.whl").write_bytes(b"PK\x03\x04mock-pydantic")
    (wheelhouse_dir / "pymavlink-2.4.50-py3-none-any.whl").write_bytes(b"PK\x03\x04mock-pymavlink")


def test_export_and_verify_cds_bundle_end_to_end(tmp_path: Path) -> None:
    """Export a CDS bundle offline (OpenSSL backend) and verify PASS + tamper REJECT."""
    bundle_dir = tmp_path / "cds-bundle"
    wheelhouse_dir = tmp_path / "wheelhouse"
    key_dir = tmp_path / "keys"
    audit_log = tmp_path / "audit.jsonl"
    promote_dir = tmp_path / "promoted"

    _create_mock_wheelhouse(wheelhouse_dir)

    res = subprocess.run(
        [
            str(EXPORT_SCRIPT),
            "--output-dir",
            str(bundle_dir),
            "--wheelhouse-dir",
            str(wheelhouse_dir),
            "--key-dir",
            str(key_dir),
            "--sig-backend",
            "openssl",
            "--include-oci",
            "0",
            "--skip-pip-download",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert res.returncode == 0, f"export-cds-bundle failed:\n{res.stdout}\n{res.stderr}"

    # Verify expected CDS bundle artifacts exist
    assert (bundle_dir / "repo.bundle").is_file()
    assert (bundle_dir / "sbom.cdx.json").is_file()
    assert (bundle_dir / "trivy-report.json").is_file()
    assert (bundle_dir / "sha256sums.txt").is_file()
    assert (bundle_dir / "sha256sums.txt.sig").is_file()
    assert (bundle_dir / "zarf" / "zarf.yaml").is_file()
    assert any((bundle_dir / "wheelhouse").glob("tactical_edge_gateway-*.whl"))

    # Verify SBOM is valid CycloneDX with real components
    sbom = json.loads((bundle_dir / "sbom.cdx.json").read_text(encoding="utf-8"))
    assert sbom["bomFormat"] == "CycloneDX"
    assert len(sbom["components"]) >= 3

    # Verify via scripts/verify-cds-bundle.sh
    pub_key = key_dir / "cds.pub"
    ver_res = subprocess.run(
        [
            str(VERIFY_SCRIPT),
            "--bundle-dir",
            str(bundle_dir),
            "--public-key",
            str(pub_key),
            "--sig-backend",
            "openssl",
            "--promote-dir",
            str(promote_dir),
            "--audit-log",
            str(audit_log),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert ver_res.returncode == 0, f"verify-cds-bundle failed:\n{ver_res.stdout}\n{ver_res.stderr}"
    verdict_json = json.loads(ver_res.stdout)
    assert verdict_json["verdict"] == "PASS"
    assert all(verdict_json["checks"].values())
    assert (promote_dir / "repo.bundle").is_file()

    # Negative Test 1: Tamper with a wheel and assert deterministic rejection
    tamper_dir = tmp_path / "tamper-bundle"
    shutil.copytree(bundle_dir, tamper_dir)
    whl = next((tamper_dir / "wheelhouse").glob("tactical_edge_gateway-*.whl"))
    whl.write_bytes(whl.read_bytes() + b"TAMPERED")

    tamper_res = verify_cds_bundle(
        tamper_dir,
        pub_key,
        sig_backend="openssl",
        audit_log=audit_log,
    )
    assert tamper_res.passed is False
    assert tamper_res.checks["sha256_manifest"] is False
    assert any("SHA256_MISMATCH" in r for r in tamper_res.reasons)

    # Negative Test 2: Smuggle unlisted file and assert rejection
    smuggle_dir = tmp_path / "smuggle-bundle"
    shutil.copytree(bundle_dir, smuggle_dir)
    (smuggle_dir / "sneaky.bin").write_bytes(b"payload")

    smuggle_res = verify_cds_bundle(smuggle_dir, pub_key, sig_backend="openssl")
    assert smuggle_res.passed is False
    assert any("UNLISTED_FILE" in r for r in smuggle_res.reasons)

    # Negative Test 3: Wrong public key rejected
    wrong_key_res = subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout"],
        capture_output=True,
        check=True,
    )
    wrong_priv = tmp_path / "wrong.key"
    wrong_pub = tmp_path / "wrong.pub"
    wrong_priv.write_bytes(wrong_key_res.stdout)
    subprocess.run(
        ["openssl", "pkey", "-in", str(wrong_priv), "-pubout", "-out", str(wrong_pub)],
        check=True,
        capture_output=True,
    )
    bad_sig_res = verify_cds_bundle(bundle_dir, wrong_pub, sig_backend="openssl")
    assert bad_sig_res.passed is False
    assert bad_sig_res.checks["signature"] is False
    assert any("INVALID_SIGNATURE" in r for r in bad_sig_res.reasons)


def test_critical_cve_rejected_by_cds_verifier(tmp_path: Path) -> None:
    """Verify CRITICAL CVE in trivy-report.json causes deterministic rejection."""
    priv = tmp_path / "cds.key"
    pub = tmp_path / "cds.pub"
    subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(priv)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)],
        check=True,
        capture_output=True,
    )

    bundle = tmp_path / "cve-bundle"
    bundle.mkdir()
    (bundle / "sbom.cdx.json").write_text(
        json.dumps(
            {
                "bomFormat": "CycloneDX",
                "specVersion": "1.5",
                "components": [{"type": "application", "name": "test", "version": "0.1.0"}],
            }
        ),
        encoding="utf-8",
    )
    (bundle / "trivy-report.json").write_text(
        json.dumps(
            {
                "SchemaVersion": 2,
                "Results": [
                    {
                        "Target": "test",
                        "Vulnerabilities": [
                            {"VulnerabilityID": "CVE-2026-99999", "Severity": "CRITICAL"}
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    from scripts.cds_bundle_tools import sha256_file

    lines = [
        f"{sha256_file(bundle / 'sbom.cdx.json')}  sbom.cdx.json",
        f"{sha256_file(bundle / 'trivy-report.json')}  trivy-report.json",
    ]
    manifest = bundle / "sha256sums.txt"
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    subprocess.run(
        [
            "openssl",
            "dgst",
            "-sha256",
            "-sign",
            str(priv),
            "-out",
            str(bundle / "sha256sums.txt.sig"),
            str(manifest),
        ],
        check=True,
        capture_output=True,
    )

    res = verify_cds_bundle(bundle, pub, sig_backend="openssl", require_git_bundle=False)
    assert res.passed is False
    assert res.checks["cve_policy"] is False
    assert any("CRITICAL_CVE_FOUND" in r for r in res.reasons)
    # Suppress unused pytest import warning if needed
    assert pytest is not None

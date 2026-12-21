#!/usr/bin/env python3
"""CDS Bundle Supply-Chain Utilities (SBOM, Trivy Gate, and Pre-Ingest Verifier).

Implements standalone, decoupled supply-chain generation and verification
compatible with the Cross-Domain Solution (CDS) bundle contract:
  - sha256sums.txt + sha256sums.txt.sig (Cosign or OpenSSL ECDSA)
  - sbom.cdx.json (CycloneDX JSON)
  - trivy-report.json (Trivy JSON with zero-CRITICAL CVE policy)
  - Strict manifest allowlist (no unhashed/smuggled files)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess  # nosec B404
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MANIFEST_FILE = "sha256sums.txt"
SIGNATURE_FILE = "sha256sums.txt.sig"
SBOM_FILE = "sbom.cdx.json"
TRIVY_FILE = "trivy-report.json"

REQUIRED_FILES = {MANIFEST_FILE, SIGNATURE_FILE, SBOM_FILE, TRIVY_FILE}
ALLOWED_UNHASHED = {MANIFEST_FILE, SIGNATURE_FILE}


@dataclass
class VerificationResult:
    """Result of pre-ingest CDS bundle verification."""

    passed: bool
    bundle_id: str
    manifest_sha256: str
    reasons: list[str] = field(default_factory=list)
    checks: dict[str, bool] = field(default_factory=dict)
    duration_ms: int = 0
    promoted_to: str | None = None


def sha256_file(path: Path) -> str:
    """Compute hex SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_project_metadata(pyproject_path: Path) -> tuple[str, str]:
    """Extract project name and version from pyproject.toml without hard deps."""
    name = "tactical-edge-gateway"
    version = "0.1.0"
    if not pyproject_path.is_file():
        return name, version
    text = pyproject_path.read_text(encoding="utf-8")
    name_match = re.search(r'^name\s*=\s*"([^"]+)"', text, re.MULTILINE)
    ver_match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if name_match:
        name = name_match.group(1)
    if ver_match:
        version = ver_match.group(1)
    return name, version


def _parse_wheel_filename(filename: str) -> tuple[str, str]:
    """Extract (package_name, version) from a PEP 427 wheel filename."""
    stem = filename[:-4] if filename.endswith(".whl") else filename
    parts = stem.split("-")
    if len(parts) >= 2:
        return parts[0].replace("_", "-"), parts[1]
    return stem, "0.0.0"


def generate_cyclonedx_sbom(
    pyproject_path: Path,
    wheelhouse_dir: Path,
    output_path: Path,
) -> dict[str, Any]:
    """Generate a CycloneDX 1.5 JSON SBOM from project metadata and wheelhouse."""
    proj_name, proj_version = _read_project_metadata(pyproject_path)
    now_iso = datetime.now(timezone.utc).isoformat()

    components: list[dict[str, Any]] = [
        {
            "type": "application",
            "name": proj_name,
            "version": proj_version,
            "purl": f"pkg:pypi/{proj_name}@{proj_version}",
        }
    ]

    seen: set[tuple[str, str]] = {(proj_name.lower(), proj_version)}
    if wheelhouse_dir.is_dir():
        for whl in sorted(wheelhouse_dir.glob("*.whl")):
            pkg_name, pkg_ver = _parse_wheel_filename(whl.name)
            key = (pkg_name.lower(), pkg_ver)
            if key in seen:
                continue
            seen.add(key)
            components.append(
                {
                    "type": "library",
                    "name": pkg_name,
                    "version": pkg_ver,
                    "purl": f"pkg:pypi/{pkg_name.lower()}@{pkg_ver}",
                    "hashes": [{"alg": "SHA-256", "content": sha256_file(whl)}],
                }
            )

    sbom: dict[str, Any] = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": now_iso,
            "component": {
                "type": "application",
                "name": proj_name,
                "version": proj_version,
            },
        },
        "components": components,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(sbom, indent=2) + "\n", encoding="utf-8")
    return sbom


def merge_trivy_reports(input_paths: list[Path], output_path: Path) -> tuple[bool, list[str]]:
    """Merge Trivy JSON reports and enforce zero-CRITICAL CVE policy."""
    merged_results: list[dict[str, Any]] = []
    critical_cves: list[str] = []

    for path in input_paths:
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for result in data.get("Results", []) or []:
            merged_results.append(result)
            for vuln in result.get("Vulnerabilities", []) or []:
                sev = str(vuln.get("Severity", "")).upper()
                if sev == "CRITICAL":
                    vid = str(vuln.get("VulnerabilityID", "UNKNOWN"))
                    pkg = str(vuln.get("PkgName", "unknown"))
                    critical_cves.append(f"{vid} ({pkg})")

    merged = {"SchemaVersion": 2, "Results": merged_results}
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    return len(critical_cves) == 0, critical_cves


def _parse_manifest(manifest_path: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for raw_line in manifest_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            raise ValueError(f"Malformed manifest line: {raw_line!r}")
        digest, relpath = parts[0].lower(), parts[1].lstrip("./")
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(f"Invalid SHA-256 digest in manifest: {digest!r}")
        entries[relpath] = digest
    return entries


def _verify_signature(
    manifest_path: Path,
    sig_path: Path,
    public_key: Path,
    sig_backend: str = "auto",
) -> tuple[bool, str]:
    if not public_key.is_file():
        return False, f"PUBLIC_KEY_MISSING: {public_key}"

    backend = sig_backend
    if backend == "auto":
        backend = "cosign" if shutil.which("cosign") else "openssl"

    if backend == "cosign":
        cmd = [
            "cosign",
            "verify-blob",
            "--offline",
            "--insecure-ignore-tlog",
            "--key",
            str(public_key),
            "--signature",
            str(sig_path),
            str(manifest_path),
        ]
    elif backend == "openssl":
        cmd = [
            "openssl",
            "dgst",
            "-sha256",
            "-verify",
            str(public_key),
            "-signature",
            str(sig_path),
            str(manifest_path),
        ]
    else:
        return False, f"UNSUPPORTED_SIG_BACKEND: {backend}"

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # nosec B603
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()[:1]
        msg = detail[0] if detail else "signature verification failed"
        return False, f"INVALID_SIGNATURE ({backend}): {msg}"
    return True, ""


def _verify_sbom(sbom_path: Path) -> tuple[bool, str]:
    try:
        data = json.loads(sbom_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"INVALID_SBOM_JSON: {exc}"

    if data.get("bomFormat") != "CycloneDX":
        return False, f"INVALID_SBOM_FORMAT: expected CycloneDX, got {data.get('bomFormat')!r}"
    if not data.get("specVersion"):
        return False, "INVALID_SBOM_SCHEMA: missing specVersion"
    components = data.get("components")
    if not isinstance(components, list) or len(components) == 0:
        return False, "EMPTY_SBOM_COMPONENTS: CycloneDX SBOM must list at least 1 component"
    return True, ""


def _verify_trivy_policy(trivy_path: Path, max_high: int | None = None) -> tuple[bool, list[str]]:
    try:
        data = json.loads(trivy_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, [f"INVALID_TRIVY_JSON: {exc}"]

    criticals: list[str] = []
    highs: list[str] = []
    for result in data.get("Results", []) or []:
        for vuln in result.get("Vulnerabilities", []) or []:
            sev = str(vuln.get("Severity", "")).upper()
            vid = str(vuln.get("VulnerabilityID", "UNKNOWN"))
            if sev == "CRITICAL":
                criticals.append(vid)
            elif sev == "HIGH":
                highs.append(vid)

    reasons: list[str] = []
    if criticals:
        reasons.append(
            f"CRITICAL_CVE_FOUND: {len(criticals)} critical CVE(s): {', '.join(criticals[:5])}"
        )
    if max_high is not None and len(highs) > max_high:
        reasons.append(f"HIGH_CVE_THRESHOLD_EXCEEDED: {len(highs)} > {max_high}")
    return len(reasons) == 0, reasons


def _verify_git_bundle(bundle_path: Path) -> tuple[bool, str]:
    if not bundle_path.is_file():
        return False, "MISSING_GIT_BUNDLE: repo.bundle"
    if not shutil.which("git"):
        return True, ""
    proc = subprocess.run(  # nosec B603 B607
        ["git", "bundle", "verify", str(bundle_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()[:1]
        msg = detail[0] if detail else "git bundle verify failed"
        return False, f"INVALID_GIT_BUNDLE: {msg}"
    return True, ""


def verify_cds_bundle(
    bundle_dir: Path,
    public_key: Path,
    *,
    sig_backend: str = "auto",
    max_high_cves: int | None = None,
    promote_dir: Path | None = None,
    audit_log: Path | None = None,
    require_git_bundle: bool = True,
) -> VerificationResult:
    """Validate a CDS bundle against the full Cross-Domain contract."""
    started = time.monotonic()
    bundle_dir = bundle_dir.resolve()
    bundle_id = bundle_dir.name
    reasons: list[str] = []
    checks: dict[str, bool] = {
        "required_files": False,
        "signature": False,
        "sha256_manifest": False,
        "sbom": False,
        "cve_policy": False,
    }
    if require_git_bundle:
        checks["git_bundle"] = False

    manifest_path = bundle_dir / MANIFEST_FILE
    sig_path = bundle_dir / SIGNATURE_FILE
    sbom_path = bundle_dir / SBOM_FILE
    trivy_path = bundle_dir / TRIVY_FILE
    git_bundle_path = bundle_dir / "repo.bundle"

    manifest_sha = sha256_file(manifest_path) if manifest_path.is_file() else "MISSING"

    missing_req = sorted(f for f in REQUIRED_FILES if not (bundle_dir / f).is_file())
    if missing_req:
        for filename in missing_req:
            if filename == SBOM_FILE:
                reasons.append(f"MISSING_SBOM: {filename}")
            elif filename == TRIVY_FILE:
                reasons.append(f"MISSING_TRIVY_REPORT: {filename}")
            elif filename == SIGNATURE_FILE:
                reasons.append(f"MISSING_SIGNATURE: {filename}")
            else:
                reasons.append(f"MISSING_REQUIRED_FILE: {filename}")
    else:
        checks["required_files"] = True

    if manifest_path.is_file() and sig_path.is_file():
        sig_ok, sig_err = _verify_signature(
            manifest_path, sig_path, public_key, sig_backend=sig_backend
        )
        checks["signature"] = sig_ok
        if not sig_ok:
            reasons.append(sig_err)

    if manifest_path.is_file():
        try:
            expected = _parse_manifest(manifest_path)
            manifest_ok = True
            for relpath, expected_digest in expected.items():
                target = bundle_dir / relpath
                if not target.is_file():
                    reasons.append(f"MISSING_MANIFEST_FILE: {relpath}")
                    manifest_ok = False
                    continue
                actual_digest = sha256_file(target)
                if actual_digest != expected_digest:
                    reasons.append(
                        f"SHA256_MISMATCH: {relpath} "
                        f"(expected {expected_digest[:12]}, got {actual_digest[:12]})"
                    )
                    manifest_ok = False

            actual_files = {
                p.relative_to(bundle_dir).as_posix() for p in bundle_dir.rglob("*") if p.is_file()
            }
            unlisted = sorted(actual_files - set(expected.keys()) - ALLOWED_UNHASHED)
            if unlisted:
                reasons.append(f"UNLISTED_FILE: {', '.join(unlisted)}")
                manifest_ok = False

            for must_hash in (SBOM_FILE, TRIVY_FILE):
                if must_hash not in expected:
                    reasons.append(f"UNHASHED_REQUIRED_FILE: {must_hash}")
                    manifest_ok = False

            checks["sha256_manifest"] = manifest_ok
        except ValueError as exc:
            reasons.append(f"INVALID_MANIFEST: {exc}")

    if sbom_path.is_file():
        sbom_ok, sbom_err = _verify_sbom(sbom_path)
        checks["sbom"] = sbom_ok
        if not sbom_ok:
            reasons.append(sbom_err)

    if trivy_path.is_file():
        cve_ok, cve_errs = _verify_trivy_policy(trivy_path, max_high=max_high_cves)
        checks["cve_policy"] = cve_ok
        reasons.extend(cve_errs)

    if require_git_bundle:
        git_ok, git_err = _verify_git_bundle(git_bundle_path)
        checks["git_bundle"] = git_ok
        if not git_ok:
            reasons.append(git_err)

    passed = all(checks.values()) and len(reasons) == 0
    promoted_to: str | None = None
    if passed and promote_dir is not None:
        promote_dir = promote_dir.resolve()
        if promote_dir.exists():
            shutil.rmtree(promote_dir)
        shutil.copytree(bundle_dir, promote_dir)
        promoted_to = str(promote_dir)

    duration_ms = int((time.monotonic() - started) * 1000)
    result = VerificationResult(
        passed=passed,
        bundle_id=bundle_id,
        manifest_sha256=manifest_sha,
        reasons=reasons,
        checks=checks,
        duration_ms=duration_ms,
        promoted_to=promoted_to,
    )

    if audit_log is not None:
        audit_log.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "bundle_id": bundle_id,
            "bundle_path": str(bundle_dir),
            "manifest_sha256": manifest_sha,
            "verdict": "PASS" if passed else "REJECT",
            "reasons": reasons,
            "checks": checks,
            "duration_ms": duration_ms,
            "promoted_to": promoted_to,
        }
        with audit_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")

    return result


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser."""
    parser = argparse.ArgumentParser(description="CDS Bundle Supply-Chain Utilities")
    sub = parser.add_subparsers(dest="command", required=True)

    s = sub.add_parser("sbom", help="Generate CycloneDX JSON SBOM from pyproject + wheelhouse.")
    s.add_argument("--pyproject", type=Path, required=True)
    s.add_argument("--wheelhouse-dir", type=Path, required=True)
    s.add_argument("--output", type=Path, required=True)

    t = sub.add_parser("merge-trivy", help="Merge Trivy JSON reports and enforce zero CRITICAL.")
    t.add_argument("--output", type=Path, required=True)
    t.add_argument("--input", type=Path, action="append", required=True)

    v = sub.add_parser("verify", help="Verify a CDS bundle prior to high-side ingest.")
    v.add_argument("--bundle-dir", type=Path, required=True)
    v.add_argument("--public-key", type=Path, required=True)
    v.add_argument("--sig-backend", choices=["auto", "cosign", "openssl"], default="auto")
    v.add_argument("--max-high-cves", type=int, default=None)
    v.add_argument("--promote-dir", type=Path, default=None)
    v.add_argument("--audit-log", type=Path, default=None)
    v.add_argument("--no-git-bundle-check", action="store_true")
    v.add_argument("--json", action="store_true", dest="as_json")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    args = build_parser().parse_args(argv)
    if args.command == "sbom":
        sbom = generate_cyclonedx_sbom(args.pyproject, args.wheelhouse_dir, args.output)
        print(
            f"[cds-bundle] Generated CycloneDX SBOM with {len(sbom['components'])} "
            f"component(s): {args.output}"
        )
        return 0

    if args.command == "merge-trivy":
        ok, crits = merge_trivy_reports(args.input, args.output)
        if not ok:
            print(
                f"FAIL: CRITICAL CVE(s) detected in Trivy scan: {', '.join(crits[:5])}",
                file=sys.stderr,
            )
            return 1
        print(f"[cds-bundle] Trivy zero-CRITICAL gate passed: {args.output}")
        return 0

    if args.command == "verify":
        res = verify_cds_bundle(
            args.bundle_dir,
            args.public_key,
            sig_backend=args.sig_backend,
            max_high_cves=args.max_high_cves,
            promote_dir=args.promote_dir,
            audit_log=args.audit_log,
            require_git_bundle=not args.no_git_bundle_check,
        )
        if args.as_json:
            print(
                json.dumps(
                    {
                        "verdict": "PASS" if res.passed else "REJECT",
                        "bundle_id": res.bundle_id,
                        "manifest_sha256": res.manifest_sha256,
                        "checks": res.checks,
                        "reasons": res.reasons,
                        "duration_ms": res.duration_ms,
                        "promoted_to": res.promoted_to,
                    },
                    indent=2,
                )
            )
        else:
            verdict = "PASS" if res.passed else "REJECT"
            print(f"[verify-cds-bundle] {verdict} bundle={res.bundle_id} ({res.duration_ms}ms)")
            for name, ok in res.checks.items():
                print(f"  - {name}: {'OK' if ok else 'FAIL'}")
            for reason in res.reasons:
                print(f"  ! {reason}")
            if res.promoted_to:
                print(f"  -> promoted to: {res.promoted_to}")
        return 0 if res.passed else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())

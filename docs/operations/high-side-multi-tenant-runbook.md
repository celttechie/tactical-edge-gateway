# High-Side Multi-Tenant Verification Runbook (`tactical-edge-gateway` + `airgap-build-factory`)

This runbook documents the end-to-end verification flow onboarding **`tactical-edge-gateway`** as a mission tenant flowing through the **`airgap-build-factory`** two-enclave platform.

> **Architectural Boundary:** `tactical-edge-gateway` and `airgap-build-factory` remain strictly decoupled repositories connected **solely through the Cross-Domain Solution (CDS) bundle contract** (`sha256sums.txt`, `sha256sums.txt.sig`, `sbom.cdx.json`, `trivy-report.json`, `repo.bundle`, and `wheelhouse/`). Neither repository vendors or embeds the other.

---

## 1. CDS Bundle Contract

`make export-cds-bundle` (`scripts/export-cds-bundle.sh`) emits a deterministic transfer directory (`dist/cds-bundle/`) conforming to `cds-guard` expectations:

| Artifact | Purpose | Verification Rule |
| :--- | :--- | :--- |
| `repo.bundle` | Git bundle snapshot of tagged/HEAD source commit | Verified with `git bundle verify` and SHA-256 manifest |
| `wheelhouse/` | Offline Python wheels (host `manylinux` + Alpine `musllinux` `cp311`) + `requirements.txt` | All `.whl` files hashed in `sha256sums.txt` |
| `zarf/` | Declarative Zarf package definition and Kubernetes manifests | Hashed in `sha256sums.txt` |
| `oci/` *(optional)* | Saved OCI image tarball + `.sig` when container image is present | Hashed in `sha256sums.txt` |
| `sbom.cdx.json` | CycloneDX 1.5 JSON SBOM (`syft` or wheelhouse metadata fallback) | Must be CycloneDX with `>= 1` components and listed in manifest |
| `trivy-report.json` | Merged Trivy FS + Image JSON scan report | Enforces **0 `CRITICAL` CVEs** and listed in manifest |
| `sha256sums.txt` | Sorted SHA-256 manifest of every file in bundle | Strict allowlist: zero unlisted/smuggled files allowed |
| `sha256sums.txt.sig` | Offline `cosign sign-blob` or OpenSSL ECDSA P-256 signature | Verified offline against trusted CDS public key |

---

## 2. Stage 1 — Low-Side Build & CDS Bundle Export (`tactical-edge-gateway`)

From the `tactical-edge-gateway` repository root:

```bash
# 1. Build rootless container image (optional, enables OCI export + Trivy image scan)
make docker-build

# 2. Export signed CDS bundle (git bundle, wheelhouse, Zarf, CycloneDX SBOM, Trivy, manifest, sig)
make export-cds-bundle

# 3. Run tenant pre-ingest verification
./scripts/verify-cds-bundle.sh \
  --bundle-dir dist/cds-bundle \
  --audit-log dist/compliance/cds-audit.jsonl
```

---

## 3. Stage 2 — Cross-Domain Gate Validation (`airgap-build-factory` `cds-guard`)

Pass the exported `dist/cds-bundle/` and public key across the boundary into `airgap-build-factory`'s `cds-guard` validator:

```bash
# Run from airgap-build-factory against the tactical-edge-gateway CDS bundle
PYTHONPATH=/path/to/airgap-build-factory/cds-guard python3 -m cds_guard verify \
  --bundle-dir /path/to/tactical-edge-gateway/dist/cds-bundle \
  --public-key /tmp/tactical-edge-gateway-cds-keys/cds.pub \
  --audit-log /tmp/cds-audit.jsonl \
  --promote-dir /tmp/high-side-ingest
```

> **Tamper Proof:** Modifying a single byte in any wheel, manifest, or `repo.bundle` (or smuggling an unlisted file) causes deterministic `REJECT` (`SHA256_MISMATCH` / `UNLISTED_FILE`) without modifying `--promote-dir`.

---

## 4. Stage 3 — High-Side Zero-Egress Offline Rebuild & Headless HIL CI

Inside the `high-side` zero-egress enclave (`.gitea/workflows/high-side-offline-ci.yaml`):

1. **Zero-Egress Verification:** Confirms outbound HTTPS (e.g., `https://pypi.org`) is blocked while internal services (`gitea-high-side`, `zot-registry`, `package-mirror`) respond HTTP `200`.
2. **Offline Python Environment:** Installs `tactical-edge-gateway` and test runners with `PIP_NO_INDEX=1 --find-links=/cache/wheelhouse --no-build-isolation`.
3. **Zero-Egress Container Rebuild:** Copies offline wheels into `packaging/wheelhouse/` and runs:
   ```bash
   docker build --network=none --build-arg OFFLINE_BUILD=1 \
     -t zot-registry.high-side.svc.cluster.local:5000/tactical-edge-gateway:0.1.0 .
   ```
   Then pushes to the internal Zot registry and signs offline with `cosign sign --tlog-upload=false`.
4. **Headless MAVLink + ROS2 DIL Simulation Gate:**
   ```bash
   make offline-ci-sim
   # Equivalent to:
   # python3 scripts/run-e2e-simulation.py --headless --duration 3.0 \
   #   --outage-start 0.8 --outage-duration 1.0 --rate 10.0 --tak-port 0 \
   #   --junit-xml dist/hil-junit.xml
   ```
   Verifies airborne UAV (`a-f-A-M-F`) MAVLink ingest, ground rover (`a-f-G-E-V-U`) ROS2 ingest, circuit breaker trip during RF blackout, SQLite WAL buffering, lossless backfill on reconnect (`0.00%` loss), and JUnit XML output.

---

## 5. Stage 4 — Kyverno v1.20 CEL Admission & MITRE SAF Evidence

Validate the hardened tenant deployment (`compliance/kyverno/high-side-gateway-deployment.yaml`) against Kyverno v1.20 CEL DISA STIG + offline Cosign rules and emit ISSO-ready compliance artifacts:

```bash
./scripts/validate-kyverno-compliance.sh \
  --out-dir dist/compliance \
  --audit-log dist/compliance/cds-audit.jsonl \
  --junit-xml dist/hil-junit.xml \
  --strict
```

Outputs in `dist/compliance/`:
- `compliance-hdf.json`: MITRE SAF Heimdall Data Format JSON mapped to NIST SP 800-53 (`RA-5`, `CM-6`, `AC-6`, `SC-39`, `SI-7`, `SA-12`, `SI-4`, `AU-2`).
- `disa-stig.ckl`: DISA STIG Viewer XML checklist with `NotAFinding` status for all evaluated controls (`TEG-RA-5`, `TEG-CM-6`, `TEG-SI-7`, `TEG-SI-4`).

When connected to a Kubernetes `high-side` cluster with Kyverno v1.20+ active, `validate-kyverno-compliance.sh` automatically collects live `PolicyReport` CRDs from the `high-side` namespace and folds their pass/fail counts into the generated HDF and `.ckl` evidence.

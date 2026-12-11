# Milestone 7: High-Side Offline Rebuild & Automated HIL/Simulation CI Validation

**Goal:** Prove that `tactical-edge-gateway` can be **rebuilt from source, tested with automated synthetic MAVLink/ROS2 -> CoT simulation, and compliance-validated via Kyverno (Cosign + K8s DISA STIG) + MITRE SAF (HDF/CKL)** completely offline inside a zero-egress enclave (`airgap-build-factory` `high-side` or `airgapped-sandbox-vm`).

## Deliverables
1. **Offline Rebuild Workflow (`.gitea/workflows/high-side-offline-ci.yaml`)**
   - Mirror CI workflow configured for offline runners (`PIP_NO_INDEX=1 --find-links=/cache/wheelhouse`, internal `Zot` OCI registry).
   - Rebuild the rootless container image from the transferred git bundle and wheelhouse with zero outbound internet access.
2. **Automated Headless HIL / Synthetic Flight Simulation Gate**
   - Execute deterministic synthetic MAVLink + ROS2 telemetry injection and DIL store-and-forward outage/recovery assertions (`scripts/run-e2e-simulation.py` headless mode + `pytest`) inside the offline CI pipeline, outputting JUnit XML test artifacts.
3. **Kyverno Admission + MITRE SAF Compliance Gate & End-to-End Runbook**
   - Deploy the rebuilt rootless `tactical-edge-gateway` image into `high-side` under **Kyverno v1.20 CEL STIG + offline Cosign** admission policies (replacing legacy Lula v1).
   - Generate ISSO-ready **MITRE SAF HDF JSON + DISA `.ckl`** evidence artifacts alongside test results, and document the end-to-end multi-tenant verification runbook linking `tactical-edge-gateway` and `airgap-build-factory`.

## Acceptance Criteria
- Full source-to-image rebuild, synthetic autonomy simulation suite, Kyverno STIG/Cosign admission check, and MITRE SAF compliance evidence pass inside a verified zero-egress environment.

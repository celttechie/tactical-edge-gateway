# 11. Kyverno v1.20 CEL Admission Control & MITRE SAF Evidence Pipeline

Date: 2026-12-11

## Status
Accepted (Supersedes [ADR-0007](0007-continuous-compliance-and-oscal-assessment-lula.md))

## Context
In Milestone 4 ([ADR-0007](0007-continuous-compliance-and-oscal-assessment-lula.md)), `tactical-edge-gateway` prototyped compliance-as-code with Defense Unicorns Lula v1 (`oscal-component.yaml` + embedded OPA/Rego validations). As `tactical-edge-gateway` is onboarded as a mission tenant into a two-enclave air-gapped build factory (`airgap-build-factory`), two architectural needs emerge:

1. **Cluster-Enforced Admission Control:** Kubernetes workloads entering a zero-egress high-side enclave must be enforced at admission time via native Kubernetes validating policies (Kyverno v1.20+ CEL `NamespacedValidatingPolicy` for DISA STIG pod hardening and `NamespacedImageValidatingPolicy` for offline Cosign image signature verification), rather than out-of-band Rego-only checks.
2. **ISSO-Ready Accreditation Artifacts:** Authorizing officials require standardized **MITRE SAF Heimdall Data Format (HDF)** JSON and **DISA STIG Viewer (`.ckl`)** XML checklists backed by real Trivy CVE scans, CDS transfer audit logs, Kyverno `PolicyReport` CRDs, and automated HIL/DIL simulation JUnit results.
3. **Strict Repository Decoupling:** `tactical-edge-gateway` must remain completely decoupled from `airgap-build-factory`—connecting only through the Cross-Domain Solution (CDS) bundle contract and standard Kubernetes/NIST/MITRE schemas.

## Decision
1. Adopt **Kyverno v1.20+ CEL** (`high-side-stig-hardening` and `high-side-verify-cosign-images`) as the target high-side admission control baseline, with hardened tenant manifests under `compliance/kyverno/high-side-gateway-deployment.yaml` using pinned internal Zot registry image tags (`zot-registry.high-side.svc.cluster.local:5000/tactical-edge-gateway:0.1.0`).
2. Replace legacy Lula v1 as the active compliance gate with `scripts/validate-kyverno-compliance.sh` and `scripts/compliance_evidence.py`, generating validated **MITRE SAF HDF JSON** (`compliance-hdf.json`) and **DISA STIG `.ckl` XML** (`disa-stig.ckl`) mapped to NIST SP 800-53 controls (`RA-5`, `CM-6`, `AC-6`, `SC-39`, `SI-7`, `SA-12`, `SI-4`, `AU-2`).
3. Keep `compliance/lula/` archived in place for historical reference while directing `make compliance-validate` and `.gitea/workflows/high-side-offline-ci.yaml` to the Kyverno + MITRE SAF pipeline.

## Consequences
- Every high-side CI run produces verifiable, ISSO-ready HDF and `.ckl` evidence alongside headless MAVLink/ROS2 DIL JUnit artifacts.
- `tactical-edge-gateway` enforces pinned image tags, non-root execution (`UID 10001`), read-only root filesystems, dropped `ALL` Linux capabilities, and explicit resource limits compatible with live Kyverno v1.20 CEL webhooks.
- Zero coupling or vendoring of `airgap-build-factory` is introduced into `tactical-edge-gateway`.

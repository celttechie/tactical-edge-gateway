# Milestone 6: Low-Side Supply Chain Attestation & Cross-Domain (CDS) Build Bundle

**Goal:** Extend `tactical-edge-gateway` CI from basic container/Zarf packaging into a verifiable **Low-Side -> High-Side Cross-Domain Transfer (CDS) Bundle** containing offline Python wheels, CycloneDX SBOMs, Trivy security scans, Cosign signatures, and a deterministic git bundle ready for offline high-side rebuilds (integrating with `airgap-build-factory` and `airgapped-sandbox-vm`).

## Deliverables
1. **Offline Python Wheelhouse & Source Git Bundle Export (`Makefile` + GitHub Actions)**
   - Add `make export-cds-bundle` target exporting:
     - `git bundle create` snapshot of the tagged commit
     - Offline `pip download` wheelhouse (`dist/wheelhouse/`) for zero-egress builds
     - Container OCI archive + `packages/zarf/zarf.yaml` bundle
2. **SBOM Generation (`syft`), Vulnerability Gate (`trivy`) & Artifact Signing (`cosign`)**
   - Generate CycloneDX JSON SBOM for both the Python environment and container image.
   - Enforce a zero-CRITICAL CVE gate in CI.
   - Sign the SHA-256 bundle manifest and OCI artifacts using `cosign`.
3. **Cross-Domain Transfer Verification Script (`scripts/verify-cds-bundle.sh`)**
   - Verify Cosign signature, SHA-256 checksums, and SBOM integrity prior to ingest into `airgapped-sandbox-vm` or `airgap-build-factory` (`high-side`).

## Acceptance Criteria
- `make export-cds-bundle && scripts/verify-cds-bundle.sh` succeeds locally and in GitHub Actions; tampering with any wheel or manifest fails verification deterministically.

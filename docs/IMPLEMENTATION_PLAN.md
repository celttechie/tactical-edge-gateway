# Tactical Edge Gateway - Implementation Plan

This document details the engineering roadmap and execution plan for the **Tactical Edge Gateway**, designed to bridge heterogeneous autonomy and unmanned systems pub/sub telemetry (**MAVLink** and **ROS2/DDS**) to tactical C2 platforms (**Cursor on Target / TAK Server**) over contested DIL networks, packaged declaratively with **Zarf** and audited continuously with **Lula**.

---

## 1. Architectural Phases

```mermaid
flowchart LR
    Phase1["Phase 1: Multi-Protocol Ingestion\n(MAVLink + Synthetic)"] --> Phase2["Phase 2: ROS2 & CoT Translation\n(Air/Ground MIL-STD Symbology)"]
    Phase2 --> Phase3["Phase 3: DIL Resilience\n(Store & Forward Buffer)"]
    Phase3 --> Phase35["Phase 3.5: Core Modularization\n(EvictingQueue + AsyncService)"]
    Phase35 --> Phase4["Phase 4: Air-Gap & Compliance\n(Zarf Bundle + Lula OSCAL)"]
    Phase4 --> Phase5["Phase 5: E2E Demonstration\n(ATAK Moving Map)"]
    Phase5 --> Phase6["Phase 6: Low-Side CDS Bundle\n(Wheelhouse + SBOM + Trivy + Sign)"]
    Phase6 --> Phase7["Phase 7: High-Side Offline CI\n(Zero-Egress + HIL + Kyverno/SAF)"]
```

### Phase 1: Multi-Protocol Ingestion Adapters & Data Modeling (Completed)
* [x] Define strongly typed telemetry dataclasses (`TelemetryFrame`, `GeodeticPosition`, `AttitudeVector`, `PlatformHealth`, `VehicleDomain`).
* [x] Implement `MavlinkAdapter` ingesting UAV telemetry (`GLOBAL_POSITION_INT`, `ATTITUDE`, `HEARTBEAT`, `SYS_STATUS`) over UDP (port 14550) via `pymavlink`.
* [x] Implement `SyntheticAdapter` with simulated waypoint flight/ground navigation paths.
* [x] Add unit and live loopback network integration tests verifying schema serialization, MAVLink packet parsing, multi-vehicle state aggregation, and rate throttling.

### Phase 2: ROS2 Ingestion, CoT Transformation & TAK Network Egress (Completed)
* [x] Implement `ROS2Adapter` subscribing to `sensor_msgs/NavSatFix` and `nav_msgs/Odometry`.
* [x] Implement `CoTTransformer` generating standard MITRE Cursor on Target (CoT) XML.
* [x] Calculate domain-specific affiliation and symbology tags:
  * Air Autonomy (UAV): `a-f-A-M-F` (Friendly Airborne Drone).
  * Ground Autonomy (UGV): `a-f-G-E-V-U` (Friendly Ground Unmanned Vehicle).
* [x] Build asynchronous network egress clients supporting:
  * UDP broadcast / multicast (port 4242 / 6969).
  * TCP streaming with reconnection loop.
* [x] Validate generated XML against MITRE CoT schemas.

### Phase 3: DIL Resilience & Disconnected Store-and-Forward (Completed)
* [x] Implement SQLite-backed persistent buffer in WAL mode (`SqliteBuffer`).
* [x] Track queue delivery states (`PENDING`, `TRANSMITTING`, `SYNCED`, `FAILED`, `EXPIRED`).
* [x] Implement network circuit breaker with health probes (`CircuitBreaker`).
* [x] Implement rate-limited backlog synchronization upon radio link recovery (`StoreAndForwardWorker`).
* [x] Add end-to-end integration test validating severed links and burst recovery.

### Phase 3.5: Core Abstractions Refactoring & Codebase Modularization (Completed)
* [x] Centralize bounded FIFO drop-oldest concurrency logic into `EvictingQueue`.
* [x] Standardize asynchronous lifecycle and context management into `AsyncService`.
* [x] Consolidate Euler angle clamping and coordinate normalization.
* [x] Decouple `GatewayEngine` initialization from CLI args using `GatewayConfig` Pydantic models.
* [x] Harmonize operational metrics under unified `Stats` hierarchy.

### Phase 4: Rootless Containerization, Zarf Packaging & Lula Compliance (Completed)
* [x] Implement 12-factor configuration via `pydantic-settings`, supporting nested environment variables (`TEG_*`) and `.env` files.
* [x] Build multi-stage Dockerfile adhering to DISA Container Hardening STIG (non-root `edgeuser` UID 10001, read-only rootfs).
* [x] Create declarative `zarf.yaml` package bundling:
  * Gateway container image.
  * FreeTAKServer container image.
  * Kubernetes Restricted Pod Security Standards manifests.
* [x] Integrate Defense Unicorns **Lula** (`compliance/lula/oscal-component.yaml` / `lula.yaml`) mapping deployment to NIST SP 800-53 Rev 5 controls (SC-8, AC-3, AC-6, SI-4) and documenting FreeTAKServer deviation (`KSV-0014`).
* [x] Test offline packaging with `zarf package create`, air-gap inspection, and automated compliance validation.

### Phase 5: End-to-End Validation & ATAK Demonstration (Completed)
* [x] Run automated end-to-end integration scenario traversing airborne drone paths and ground rover routes simultaneously (`tests/integration/test_m5_dil_e2e.py`).
* [x] Package ready-to-import ATAK-CIV / WinTAK mission package and connectivity documentation (`packages/atak/`, `docs/operations/atak-civ-connectivity-guide.md`).
* [x] Demonstrate real-time blue force tracking, link drop recovery, circuit breaker tripping, and zero-loss historical breadcrumb synchronization (`scripts/run-e2e-simulation.py`, `make demo`).
* [x] Author operational demonstration runbook covering local, containerized, and air-gapped deployment profiles (`docs/operations/demonstration-runbook.md`).

### Phase 6: Low-Side Supply Chain Attestation & CDS Bundle (Completed)
* [x] Implement `make export-cds-bundle` (`scripts/export-cds-bundle.sh`) exporting tagged git bundle (`repo.bundle`), multi-platform offline Python wheelhouse (`dist/wheelhouse/`), Zarf definitions, and optional OCI tarball.
* [x] Integrate CycloneDX SBOM generation (`syft` + wheelhouse metadata generator), Trivy zero-`CRITICAL` CVE gate (`trivy-report.json`), deterministic SHA-256 manifest (`sha256sums.txt`), and offline Cosign/OpenSSL ECDSA signing (`sha256sums.txt.sig`) in CI (`.github/workflows/ci.yaml`).
* [x] Implement standalone pre-ingest validator `scripts/verify-cds-bundle.sh` (`make verify-cds-bundle`) matching the `cds-guard` bundle contract with strict allowlist and tamper rejection.

### Phase 7: High-Side Offline Rebuild, Headless HIL & Kyverno/SAF Gate (Completed)
* [x] Add high-side offline Gitea Actions workflow (`.gitea/workflows/high-side-offline-ci.yaml`) with `PIP_NO_INDEX=1`, zero-egress verification, and `--network=none` container rebuild support (`Dockerfile` + `packaging/wheelhouse/`).
* [x] Add `--headless` and `--junit-xml` modes to `scripts/run-e2e-simulation.py` (`make offline-ci-sim`) exercising live MAVLink + ROS2 -> CoT ingestion and DIL store-and-forward recovery.
* [x] Replace legacy Lula v1 with Kyverno v1.20 CEL DISA STIG + offline Cosign admission manifests (`compliance/kyverno/high-side-gateway-deployment.yaml`, [ADR-0011](adr/0011-kyverno-cel-and-mitre-saf-compliance.md)), MITRE SAF HDF + DISA `.ckl` evidence generation (`scripts/validate-kyverno-compliance.sh`, `make compliance-validate`), and multi-tenant runbook (`docs/operations/high-side-multi-tenant-runbook.md`).


---

## 2. Technical Stack & Standards Alignment

| Domain | Selected Technology | Standard / Reference |
| :--- | :--- | :--- |
| **Language & Runtime** | Python 3.10+ / Asyncio | PEP 621 / PyPA |
| **UAS Telemetry** | MAVLink (`pymavlink`) | MAVLink 2.0 Protocol (Micro Air Vehicle Link) |
| **Ground Autonomy** | ROS2 / DDS | ROS2 Galactic/Humble (`rclpy` / DDS pub-sub) |
| **Military C2 Schema** | Cursor on Target (CoT) XML | MITRE / MIL-STD-2525 Symbology |
| **Storage & Buffer** | SQLite (WAL Mode) | ACID Persistent Edge Store / CRDT Ordering |
| **Air-Gap Packaging** | Defense Unicorns Zarf | OCI Distribution / Zarf v0.32+ |
| **Cross-Domain Supply Chain** | Syft, Trivy, Cosign & SHA-256 Manifests | CycloneDX 1.5 / NIST SP 800-53 (RA-5, SI-7) |
| **Compliance as Code** | Kyverno v1.20 CEL + MITRE SAF (HDF / `.ckl`) | DISA K8s STIG / NIST SP 800-53 Rev 5 ([ADR-0011](adr/0011-kyverno-cel-and-mitre-saf-compliance.md)) |
| **Identity & Security** | Ed25519 / HKDF-SHA256 | RFC 8032 / RFC 5869 |

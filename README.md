# Tactical Edge Gateway (`tactical-edge-gateway`)

[![Status](https://img.shields.io/badge/Status-Milestones%201--7%20Complete%20%7C%20Project%20Verified-brightgreen.svg)](docs/IMPLEMENTATION_PLAN.md)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-brightgreen.svg)](pyproject.toml)
[![Zarf](https://img.shields.io/badge/Packaging-Defense%20Unicorns%20Zarf-orange.svg)](packages/zarf/zarf.yaml)
[![Compliance](https://img.shields.io/badge/Compliance-Kyverno%20CEL%20%2B%20MITRE%20SAF-teal.svg)](docs/adr/0011-kyverno-cel-and-mitre-saf-compliance.md)
[![Security](https://img.shields.io/badge/Identity-Deterministic%20Ed25519-purple.svg)](scripts/generate-deterministic-keys.py)


An air-gapped, resilient tactical telemetry gateway bridging heterogeneous autonomy and unmanned systems data streams (**MAVLink** and **ROS2 / DDS**) to military Command and Control (C2) situational awareness tools (**Cursor on Target / TAK Server**) over contested, disconnected (DIL) tactical radio links.

---

## Architecture Overview

```mermaid
flowchart TD
    subgraph Edge["Tactical Autonomous Edge (UAV / UGV / Payloads)"]
        direction TB
        subgraph AutonomySources["Heterogeneous Autonomy Telemetry"]
            UAV["Air Autonomy\n(MAVLink / PX4 / UDP 14550)"]
            UGV["Ground Robotics\n(ROS2 / DDS)"]
        end

        Gateway["Tactical Edge Gateway Engine\n(Telemetry Normalization & Router)"]
        DB[("Local SQLite WAL\nStore & Forward Buffer")]

        UAV -- "Binary MAVLink Stream" --> Gateway
        UGV -- "Pub/Sub Topics" --> Gateway
        Gateway -- "If Radio Disconnected" --> DB
        DB -- "Throttled Replay on Reconnect" --> Gateway
    end

    subgraph RF["Contested Tactical Link (DIL / MANET)"]
        Link["Lossy Radio Link\n(Silvus / TrellisWare / Mesh RF)"]
    end

    subgraph C2["Tactical Platform / C2 Operations"]
        TAK["TAK Server / FreeTAKServer\n(CoT Ingestion Port 4242)"]
        ATAK["ATAK-CIV / WinTAK / WebTAK\n(Air & Ground Blue Force Tracking)"]

        TAK --> ATAK
    end

    Gateway -- "Cursor on Target (CoT XML)\n(UDP / TCP / TLS)" --> Link
    Link --> TAK
```

---

## Key Capabilities

1. **Multi-Protocol Autonomy Ingestion:**
   * **MAVLink (UAS/Drones):** Ingests binary MAVLink streams (`HEARTBEAT`, `GLOBAL_POSITION_INT`, `ATTITUDE`, `SYS_STATUS`) over UDP port 14550 via `pymavlink`.
   * **ROS2 / DDS (UGV/Robotics):** Decoupled subscriber adapters for ROS2 `sensor_msgs/NavSatFix` and `nav_msgs/Odometry`.
   * **Synthetic Telemetry (Edge Simulator):** Generates deterministic flight and ground waypoint navigation tracks for offline headless validation and CI.
2. **Cursor on Target (CoT) & MIL-STD Symbology:** Maps multi-domain autonomy telemetry into compliant MITRE Cursor on Target (CoT) XML events, distinguishing airborne drones (`a-f-A-M-F`) from ground vehicles (`a-f-G-E-V-U`).
3. **DIL (Disconnected, Intermittent, Limited) Resilience:** Implements an embedded store-and-forward SQLite buffer that queues telemetry during radio outages and bursts historical breadcrumbs at a throttled rate upon link recovery.
4. **Declarative Air-Gap Packaging (Zarf):** Bundles all gateway layers, configuration manifests, and server containers into an offline Defense Unicorns **Zarf package** for zero-internet tactical deployments.
5. **Continuous Compliance as Code (Kyverno CEL + MITRE SAF):** Validates high-side Kubernetes workloads against **Kyverno v1.20+ CEL** DISA STIG & offline Cosign policies, emitting ISSO-ready **MITRE SAF HDF JSON** and **DISA STIG Viewer `.ckl`** checklists mapped to NIST SP 800-53 (`RA-5`, `CM-6`, `AC-6`, `SI-7`, `SI-4`).
6. **Cross-Domain Supply-Chain Bundle (CDS):** Exports signed, SBOM-attested, Trivy-scanned transfer bundles (`repo.bundle`, offline `wheelhouse/`, Zarf/OCI artifacts, CycloneDX SBOM, `sha256sums.txt.sig`) ready for decoupled `cds-guard` ingest and zero-egress high-side rebuilds.
7. **Deterministic Cryptographic Identities:** Generates reproducible Ed25519 host keypairs from an HKDF seed, eliminating the dangerous `StrictHostKeyChecking=no` anti-pattern in ephemeral testbeds.

---

## Engineering Tenets & Architectural Hygiene

This codebase emphasizes technical debt vigilance and architectural rigor over unchecked feature accretion:
* **Strategic Debt Remediation:** Following rapid multi-protocol expansion in Milestones 1–3, an intentional architectural review was conducted prior to containerization (Milestone 4). We scheduled a measured, 5-stage refactor ([Milestone 3.5](docs/milestones/milestone-3.5-core-refactoring-and-modularization.md)) to consolidate concurrency primitives into [`EvictingQueue`](docs/adr/0008-unified-queue-backpressure-and-eviction-primitives.md), unify service lifecycles via [`AsyncService`](docs/adr/0009-async-service-lifecycle-and-context-management.md), and decouple engine initialization through typed [`GatewayConfig`](docs/adr/0010-decoupled-configuration-and-engine-factory.md) models.
* **Zero-Regression Invariant:** Every atomic refactoring stage is verified through dedicated Pull Requests maintaining **100% test coverage** across all modules, passing all pre-commit hooks, and introducing zero functional regressions.
* **Documented Decision Rationale:** Every key design decision, inflection point, and trade-off is recorded as an Architecture Decision Record (ADR) capturing the *why*, not just the *what*.

---

## Directory Structure

```text
tactical-edge-gateway/
├── .gitea/workflows/             # High-side offline CI workflow (PIP_NO_INDEX=1)
├── .github/workflows/            # Low-side CI + CDS bundle export/signing workflow
├── compliance/
│   ├── kyverno/                  # Hardened high-side K8s deployment for Kyverno v1.20 CEL
│   └── lula/                     # Legacy Lula v1 OSCAL component definition (archived)
├── docs/
│   ├── IMPLEMENTATION_PLAN.md    # Step-by-step engineering roadmap
│   ├── adr/                      # Architecture Decision Records (ADRs 0001-0011)
│   ├── milestones/               # Project milestones (1 through 7)
│   ├── operations/               # ATAK guide, demo runbook & high-side multi-tenant runbook
│   └── security/                 # Threat model & deterministic key specs
├── packages/
│   ├── atak/                     # ATAK-CIV / WinTAK mission package & .pref files
│   └── zarf/                     # Air-gap Zarf package definition (zarf.yaml) & K8s manifests
├── packaging/wheelhouse/         # Staging dir for offline container wheelhouse rebuilds
├── scripts/
│   ├── cds_bundle_tools.py             # CycloneDX SBOM, Trivy gate & CDS verifier
│   ├── compliance_evidence.py          # Kyverno STIG evaluator & MITRE SAF HDF/CKL generator
│   ├── export-cds-bundle.sh            # Low-side CDS bundle exporter (make export-cds-bundle)
│   ├── generate-deterministic-keys.py  # HKDF-SHA256 Ed25519 generator
│   ├── run-e2e-simulation.py           # Interactive & headless HIL mission simulation harness
│   ├── setup-ssh.sh                    # Host config & SSH onboarding
│   ├── validate-kyverno-compliance.sh  # Kyverno STIG + MITRE SAF evidence pipeline
│   ├── validate-lula-compliance.sh     # Legacy Lula OSCAL validator
│   ├── verify-airgap-package.sh        # Air-gap Zarf package verification script
│   └── verify-cds-bundle.sh            # Cross-Domain pre-ingest bundle validator
├── src/
│   └── tactical_edge_gateway/    # Core Python application modules
├── tests/
│   ├── unit/                     # Unit test suites
│   └── integration/              # End-to-end integration tests (CDS, Kyverno, HIL, Zarf, DIL)
├── lula.yaml                     # Root symlink to compliance/lula/oscal-component.yaml
├── Makefile                      # Build, test, and automation commands
├── pyproject.toml                # Project metadata and dependencies
└── README.md
```

---

## Quickstart

### 1. Environment Setup
```bash
# Clone and enter the repository
git clone https://github.com/celttechie/tactical-edge-gateway.git
cd tactical-edge-gateway

# Set up Python virtual environment and install dependencies
make dev-install
```

### 2. Generate Deterministic Host Keys
```bash
# Generate reproducible Ed25519 keys for the testbed
make keys
```

### 3. Run Linting & Test Suites
```bash
make lint
make test
```

### 4. Air-Gapped Packaging with Zarf
```bash
# Package the gateway and its dependencies into a self-contained archive
make zarf-package
```

### 5. Automated Compliance Validation & Evidence (Kyverno CEL + MITRE SAF)
```bash
# Validate Kyverno STIG controls and generate MITRE SAF HDF JSON + DISA .ckl XML
make compliance-validate
```

### 6. Low-Side CDS Bundle Export & Verification
```bash
# Export signed git bundle, multi-platform wheelhouse, CycloneDX SBOM, and Trivy gate
make export-cds-bundle
make verify-cds-bundle
```

### 7. Interactive & Headless End-to-End Mission Demonstration
```bash
# Run interactive multi-vehicle mission with simulated contested RF blackout
make demo

# Run headless MAVLink/ROS2 DIL simulation emitting JUnit XML for offline CI
make offline-ci-sim
```

---

## Project Milestones & Verification

| Milestone | Scope & Key Capabilities | Status |
| :--- | :--- | :--- |
| **[Milestone 1](docs/milestones/milestone-1-mavlink-ingestion-and-synthetic-testbed.md)** | Multi-protocol ingestion (MAVLink 2.0 & synthetic kinematics generator) | Completed |
| **[Milestone 2](docs/milestones/milestone-2-ros2-dds-ingestion-and-cot-translation.md)** | ROS2/DDS ingestion, MIL-STD-2525 CoT transformation & egress | Completed |
| **[Milestone 3](docs/milestones/milestone-3-dil-network-resilience-and-edge-buffering.md)** | DIL resilience, SQLite WAL buffer & circuit breaker | Completed |
| **[Milestone 3.5](docs/milestones/milestone-3.5-core-refactoring-and-modularization.md)** | Core architecture refactor (`EvictingQueue`, `AsyncService`, `GatewayConfig`) | Completed |
| **[Milestone 4](docs/milestones/milestone-4-containerization-and-zarf-airgap-bundle.md)** | 12-factor config, rootless container, Zarf air-gap & Lula OSCAL compliance | Completed |
| **[Milestone 5](docs/milestones/milestone-5-end-to-end-validation-and-atak-demonstration.md)** | Full-loop DIL integration harness, ATAK-CIV mission package & demonstration runbook | Completed |
| **[Milestone 6](docs/milestones/milestone-6-low-side-supply-chain-and-cds-bundle.md)** | Low-side CDS bundle export (`repo.bundle`, wheelhouse, Syft SBOM, Trivy, Cosign/ECDSA) & pre-ingest verifier | Completed |
| **[Milestone 7](docs/milestones/milestone-7-high-side-offline-rebuild-and-hil-ci.md)** | High-side offline Gitea CI (`PIP_NO_INDEX=1`), headless MAVLink/ROS2 DIL gate & Kyverno CEL / MITRE SAF evidence | Completed |

---


## Architecture Decision Records (ADRs)

| ADR | Title | Status |
| :--- | :--- | :--- |
| [0001](docs/adr/0001-record-architecture-decisions.md) | Record Architecture Decisions | Accepted |
| [0002](docs/adr/0002-pubsub-telemetry-ingestion-nt4-mavlink.md) | Multi-Protocol Autonomy Ingestion (MAVLink and ROS2/DDS) | Accepted |
| [0003](docs/adr/0003-cursor-on-target-cot-xml-translation.md) | Cursor on Target (CoT) XML Translation & Schema Validation | Accepted |
| [0004](docs/adr/0004-disconnected-store-and-forward-crdt-buffering.md) | DIL Store-and-Forward Edge Buffering | Accepted |
| [0005](docs/adr/0005-airgap-delivery-zarf-and-container-least-privilege.md) | Air-Gap Delivery via Defense Unicorns Zarf | Accepted |
| [0006](docs/adr/0006-deterministic-cryptographic-identities-and-ssh-key-management.md) | Deterministic Cryptographic Identities & SSH Key Management | Accepted |
| [0007](docs/adr/0007-continuous-compliance-and-oscal-assessment-lula.md) | Continuous Compliance & OSCAL Assessment via Defense Unicorns Lula | Superseded by 0011 |
| [0008](docs/adr/0008-unified-queue-backpressure-and-eviction-primitives.md) | Unified Queue Backpressure & Eviction Primitives | Accepted |
| [0009](docs/adr/0009-async-service-lifecycle-and-context-management.md) | Asynchronous Service Lifecycle & Context Management | Accepted |
| [0010](docs/adr/0010-decoupled-configuration-and-engine-factory.md) | Decoupled Gateway Configuration & Engine Factory | Accepted |
| [0011](docs/adr/0011-kyverno-cel-and-mitre-saf-compliance.md) | Kyverno v1.20 CEL Admission Control & MITRE SAF Evidence Pipeline | Accepted |

---

## License

This project is licensed under the Apache 2.0 License.

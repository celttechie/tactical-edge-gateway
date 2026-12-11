"""Integration test for Milestone 7 Headless MAVLink/ROS2 DIL Simulation & JUnit XML."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

REPO_ROOT = Path(__file__).parents[2]
SIM_SCRIPT = REPO_ROOT / "scripts" / "run-e2e-simulation.py"


def test_headless_mavlink_ros2_dil_simulation_emits_junit_xml(tmp_path: Path) -> None:
    """Verify headless simulation exercises MAVLink + ROS2 -> CoT DIL outage/recovery."""
    junit_path = tmp_path / "hil-junit.xml"
    res = subprocess.run(
        [
            sys.executable,
            str(SIM_SCRIPT),
            "--headless",
            "--duration",
            "2.0",
            "--outage-start",
            "0.5",
            "--outage-duration",
            "0.6",
            "--rate",
            "10.0",
            "--tak-port",
            "0",
            "--junit-xml",
            str(junit_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, f"Headless simulation failed:\n{res.stdout}\n{res.stderr}"
    assert "0.00% (Zero Loss Under Link Disruption)" in res.stdout
    assert junit_path.is_file()

    root = ET.fromstring(junit_path.read_text(encoding="utf-8"))
    assert root.tag == "testsuite"
    assert root.attrib["tests"] == "3"
    assert root.attrib["failures"] == "0"
    assert root.attrib["errors"] == "0"
    names = {tc.attrib["name"] for tc in root.findall("testcase")}
    assert names == {
        "test_mavlink_and_ros2_multi_domain_cot_ingest",
        "test_dil_outage_circuit_breaker_and_sqlite_buffer",
        "test_link_recovery_store_and_forward_zero_loss",
    }

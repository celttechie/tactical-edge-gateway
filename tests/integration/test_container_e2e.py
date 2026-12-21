"""Integration and E2E validation for the hardened container image.

Verifies:
1. Rootless least-privilege execution (UID 10001).
2. Read-only root filesystem (--read-only) with temporary write support.
3. End-to-end telemetry pipeline (Synthetic -> CoT -> UDP egress) inside container.
4. Container healthcheck instruction.
"""

from __future__ import annotations

import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parents[2]
HIGH_SIDE_CONFIGMAP = REPO_ROOT / "compliance" / "kyverno" / "gateway-configmap.yaml"
HIGH_SIDE_DEPLOYMENT = REPO_ROOT / "compliance" / "kyverno" / "high-side-gateway-deployment.yaml"


def _is_docker_and_image_available() -> bool:
    """Return True if docker is on PATH and tactical-edge-gateway:latest image exists."""
    if not shutil.which("docker"):
        return False
    try:
        res = subprocess.run(
            ["docker", "images", "-q", "tactical-edge-gateway:latest"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return bool(res.stdout.strip())
    except (subprocess.SubprocessError, OSError):
        return False


pytestmark = pytest.mark.skipif(
    not _is_docker_and_image_available(),
    reason="Docker daemon or 'tactical-edge-gateway:latest' image not available",
)


def _get_free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_container_version_read_only() -> None:
    """Validate that the container runs with --read-only rootfs as edgeuser."""
    cmd = [
        "docker",
        "run",
        "--rm",
        "--read-only",
        "--tmpfs",
        "/tmp",
        "tactical-edge-gateway:latest",
        "--version",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
    assert res.returncode == 0
    assert "tactical-edge-gateway" in res.stdout
    assert "0.1.0" in res.stdout


def test_container_non_root_user_identity() -> None:
    """Validate UID/GID inside container matches DISA STIG rootless specification."""
    cmd = [
        "docker",
        "run",
        "--rm",
        "--entrypoint",
        "id",
        "tactical-edge-gateway:latest",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
    assert res.returncode == 0
    assert "uid=10001(edgeuser)" in res.stdout
    assert "gid=10001(edgegroup)" in res.stdout


def test_container_e2e_synthetic_udp_stream() -> None:
    """Validate full end-to-end container operation emitting CoT over UDP to host."""
    port = _get_free_udp_port()
    container_name = f"teg-test-{uuid.uuid4().hex[:8]}"

    # Set up host UDP receiver
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    receiver.settimeout(1.0)
    receiver.bind(("127.0.0.1", port))

    # Run container attached to host network for direct loopback delivery
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        container_name,
        "--network",
        "host",
        "--read-only",
        "--tmpfs",
        "/tmp",
        "-e",
        "TEG_SYNTHETIC__UID=synth-docker-01",
        "-e",
        "TEG_SYNTHETIC__CALLSIGN=DOCKER-VIPER",
        "-e",
        "TEG_SYNTHETIC__RATE_HZ=10.0",
        "-e",
        f'TEG_UDP_EGRESS=[{{"host": "127.0.0.1", "port": {port}}}]',
        "tactical-edge-gateway:latest",
    ]

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    received_packets: list[bytes] = []
    start_time = time.monotonic()
    try:
        while time.monotonic() - start_time < 5.0 and len(received_packets) < 2:
            try:
                data, _ = receiver.recvfrom(65535)
                received_packets.append(data)
            except socket.timeout:
                continue
    finally:
        # Gracefully stop the container
        subprocess.run(
            ["docker", "stop", "-t", "2", container_name], capture_output=True, check=False
        )
        proc.wait(timeout=5)
        receiver.close()

    assert len(received_packets) >= 1, "Container failed to emit CoT UDP packets to host"
    payload = received_packets[0].decode("utf-8")
    assert "<event" in payload
    assert 'version="2.0"' in payload
    assert "DOCKER-VIPER" in payload


def test_container_healthcheck_configuration() -> None:
    """Validate that the container specifies a valid HEALTHCHECK probe."""
    cmd = [
        "docker",
        "inspect",
        "--format={{json .Config.Healthcheck}}",
        "tactical-edge-gateway:latest",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
    assert res.returncode == 0
    assert "tactical_edge_gateway" in res.stdout
    assert "healthy" in res.stdout


def test_container_boots_with_k8s_configmap_and_passes_probes() -> None:
    """Validate container stays running with high-side ConfigMap and passes K8s exec probes."""
    cm = yaml.safe_load(HIGH_SIDE_CONFIGMAP.read_text(encoding="utf-8"))
    deploy = yaml.safe_load(HIGH_SIDE_DEPLOYMENT.read_text(encoding="utf-8"))
    env_data = cm["data"]
    container_spec = deploy["spec"]["template"]["spec"]["containers"][0]

    container_name = f"teg-cm-test-{uuid.uuid4().hex[:8]}"
    cmd = [
        "docker",
        "run",
        "-d",
        "--name",
        container_name,
        "--read-only",
        "--tmpfs",
        "/tmp",
        "--tmpfs",
        "/data:uid=10001,gid=10001",
    ]
    for key, value in env_data.items():
        cmd.extend(["-e", f"{key}={value}"])
    cmd.append("tactical-edge-gateway:latest")

    try:
        start = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
        assert start.returncode == 0, f"Container failed to start: {start.stderr}"

        # Allow Pydantic config loading, SQLite WAL init, and async engine boot
        time.sleep(2.5)
        state = subprocess.run(
            ["docker", "inspect", "--format={{.State.Status}}", container_name],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        logs = subprocess.run(
            ["docker", "logs", container_name],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        assert state.stdout.strip() == "running", (
            f"Container exited prematurely (status={state.stdout.strip()}):\n"
            f"STDOUT:\n{logs.stdout}\nSTDERR:\n{logs.stderr}"
        )

        # Verify SQLite WAL buffer initialized on writable /data mount
        db_check = subprocess.run(
            ["docker", "exec", container_name, "test", "-f", "/data/buffer.db"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        assert db_check.returncode == 0, "/data/buffer.db was not created on startup"

        # Execute the exact livenessProbe and readinessProbe commands within declared timeouts
        for probe_name in ("livenessProbe", "readinessProbe"):
            probe = container_spec[probe_name]
            probe_cmd = ["docker", "exec", container_name, *probe["exec"]["command"]]
            timeout_s = probe["timeoutSeconds"]
            res = subprocess.run(
                probe_cmd, capture_output=True, text=True, timeout=timeout_s, check=False
            )
            assert res.returncode == 0, f"{probe_name} failed:\n{res.stdout}\n{res.stderr}"
    finally:
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, check=False)

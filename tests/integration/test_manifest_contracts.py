"""Contract tests validating K8s manifests against GatewayConfig and runtime assumptions."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, get_args

import pytest
import yaml
from pydantic import BaseModel

from tactical_edge_gateway.core.config import GatewayConfig

REPO_ROOT = Path(__file__).parents[2]

CONFIGMAP_PATHS = [
    pytest.param(
        REPO_ROOT / "compliance" / "kyverno" / "gateway-configmap.yaml",
        id="kyverno-high-side",
    ),
    pytest.param(
        REPO_ROOT / "packages" / "zarf" / "manifests" / "gateway-configmap.yaml",
        id="zarf",
    ),
]

MANIFEST_BUNDLES = [
    pytest.param(
        REPO_ROOT / "compliance" / "kyverno" / "high-side-gateway-deployment.yaml",
        REPO_ROOT / "compliance" / "kyverno" / "gateway-configmap.yaml",
        REPO_ROOT / "compliance" / "kyverno" / "gateway-service.yaml",
        id="kyverno-high-side",
    ),
    pytest.param(
        REPO_ROOT / "packages" / "zarf" / "manifests" / "gateway-deployment.yaml",
        REPO_ROOT / "packages" / "zarf" / "manifests" / "gateway-configmap.yaml",
        REPO_ROOT / "packages" / "zarf" / "manifests" / "gateway-service.yaml",
        id="zarf",
    ),
]


def _load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"Expected YAML mapping in {path}"
    return data


def _unwrap_model_type(annotation: Any) -> type[BaseModel] | None:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for arg in get_args(annotation):
        if isinstance(arg, type) and issubclass(arg, BaseModel):
            return arg
    return None


def _validate_env_key_matches_schema(env_key: str) -> None:
    prefix = GatewayConfig.model_config.get("env_prefix", "")
    delimiter = GatewayConfig.model_config.get("env_nested_delimiter", "__")
    assert env_key.startswith(prefix), f"Unexpected non-{prefix} key in ConfigMap: {env_key}"

    parts = env_key[len(prefix) :].lower().split(delimiter)
    current_model: type[BaseModel] | None = GatewayConfig
    for idx, part in enumerate(parts):
        assert current_model is not None, f"Env key '{env_key}' traverses non-model field"
        assert (
            part in current_model.model_fields
        ), f"Env key '{env_key}' has unknown field '{part}' on {current_model.__name__}"
        if idx < len(parts) - 1:
            current_model = _unwrap_model_type(current_model.model_fields[part].annotation)


@pytest.mark.parametrize("configmap_path", CONFIGMAP_PATHS)
def test_k8s_configmaps_validate_against_gateway_config(
    configmap_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify every ConfigMap env var maps to a real field and parses via GatewayConfig."""
    for key in list(os.environ):
        if key.startswith("TEG_"):
            monkeypatch.delenv(key, raising=False)

    cm = _load_yaml(configmap_path)
    assert cm["kind"] == "ConfigMap"
    data = cm.get("data", {})
    assert isinstance(data, dict) and data

    for key, value in data.items():
        _validate_env_key_matches_schema(key)
        monkeypatch.setenv(key, str(value))

    cfg = GatewayConfig()
    assert cfg.buffer is not None
    assert cfg.buffer.db_path == "/data/buffer.db"
    assert cfg.synthetic is not None


@pytest.mark.parametrize("deploy_path,configmap_path,service_path", MANIFEST_BUNDLES)
def test_k8s_manifest_cross_references_and_probes(
    deploy_path: Path,
    configmap_path: Path,
    service_path: Path,
) -> None:
    """Verify namespace, ConfigMap, Service selector/port, mount, and probe contracts."""
    deploy = _load_yaml(deploy_path)
    cm = _load_yaml(configmap_path)
    svc = _load_yaml(service_path)

    deploy_ns = deploy["metadata"]["namespace"]
    assert cm["metadata"]["namespace"] == deploy_ns
    assert svc["metadata"]["namespace"] == deploy_ns

    pod_spec = deploy["spec"]["template"]["spec"]
    pod_labels = deploy["spec"]["template"]["metadata"]["labels"]
    selector = svc["spec"]["selector"]
    for key, value in selector.items():
        assert pod_labels.get(key) == value, (
            f"Service selector {key}={value} does not match pod labels {pod_labels} "
            f"in {deploy_path.name}"
        )

    container = pod_spec["containers"][0]
    cm_refs = [
        entry["configMapRef"]["name"]
        for entry in container.get("envFrom", [])
        if "configMapRef" in entry
    ]
    assert cm["metadata"]["name"] in cm_refs, (
        f"Deployment {deploy_path.name} does not reference ConfigMap "
        f"'{cm['metadata']['name']}' (found: {cm_refs})"
    )

    container_ports = {(p["containerPort"], p.get("protocol", "TCP")) for p in container["ports"]}
    for svc_port in svc["spec"]["ports"]:
        target = (svc_port["targetPort"], svc_port.get("protocol", "TCP"))
        assert target in container_ports, (
            f"Service port {target} in {service_path.name} not exposed by container "
            f"ports {container_ports}"
        )

    if container.get("securityContext", {}).get("readOnlyRootFilesystem") is True:
        volumes = {v["name"] for v in pod_spec.get("volumes", [])}
        mounts = {m["mountPath"]: m["name"] for m in container.get("volumeMounts", [])}
        for required_path in ("/data", "/tmp"):
            assert required_path in mounts, (
                f"readOnlyRootFilesystem=true requires writable mount at {required_path} "
                f"in {deploy_path.name}"
            )
            assert mounts[required_path] in volumes, (
                f"volumeMount {required_path} references missing volume "
                f"'{mounts[required_path]}' in {deploy_path.name}"
            )

    for probe_name in ("livenessProbe", "readinessProbe"):
        probe = container.get(probe_name)
        assert probe is not None, f"Missing {probe_name} in {deploy_path.name}"
        command = probe.get("exec", {}).get("command", [])
        assert command, f"{probe_name} must define a non-empty exec command in {deploy_path.name}"
        assert (
            probe.get("timeoutSeconds", 0) >= 5
        ), f"{probe_name}.timeoutSeconds must be >= 5s in {deploy_path.name}"

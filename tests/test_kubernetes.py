"""Unit tests for KubernetesRuntime — mock all kr8s API calls."""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import kr8s
import pytest
from httpx_ws import WebSocketDisconnect, WebSocketUpgradeError, aconnect_ws
from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response
from websockets.typing import Subprotocol

from carapace.models.config import Config
from carapace.models.config import SandboxConfig as ConfigSandbox
from carapace.sandbox.egress_check import SandboxStartupError, probe_env
from carapace.sandbox.k8s_exec_v5 import EXEC_V5_PROTOCOL, ExecProtocolError
from carapace.sandbox.kubernetes import (
    KubernetesRuntime,
    _default_command,
    _Sandboxes,
    _sanitize_pod_name,
    _standard_labels,
    _with_env_on_stdin,
)
from carapace.sandbox.runtime import (
    ContainerConfig,
    ContainerGoneError,
    ExecResult,
    Mount,
    PoolSandbox,
    ResourceLimits,
    SandboxConfig,
    SandboxListing,
    pool_members,
)
from carapace.server import _create_sandbox_runtime

# --- Helpers ---

BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not on PATH")


def _pod_raw(
    container_state: dict, *, uid: str = "pod-1", container_id: str = "c1", last_state: dict | None = None
) -> dict:
    status = {"name": "sandbox", "containerID": container_id, "state": container_state, "lastState": last_state or {}}
    return {"metadata": {"uid": uid}, "spec": {}, "status": {"containerStatuses": [status]}}


async def _lines(*lines: str) -> AsyncIterator[str]:
    for line in lines:
        yield line


def _make_runtime(*, namespace: str = "carapace", data_dir: str = "/data") -> KubernetesRuntime:
    """Build a KubernetesRuntime without triggering __init__ side effects."""
    with patch.object(KubernetesRuntime, "__init__", lambda self, **kw: None):
        rt = KubernetesRuntime.__new__(KubernetesRuntime)
    rt._namespace = namespace
    rt._pvc_claim = "carapace-data"
    rt._data_dir = Path(data_dir)
    rt._service_account = None
    rt._priority_class = None
    rt._app_instance = "carapace"
    rt._instance = "default"
    rt._session_pvc_size = "1Gi"
    rt._session_pvc_storage_class = None
    rt._resource_spec = None
    rt.resource_limits = ResourceLimits()
    rt._want_owner_ref = False
    rt._server_deployment_name = "carapace"
    rt._server_service = "carapace"
    rt._sandboxes_name = "carapace-sandboxes"
    rt._sandbox_owner = None
    rt._sandbox_owner_lookup_done = False
    return rt


# --- _sanitize_pod_name ---


def test_sanitize_pod_name_basic():
    assert _sanitize_pod_name("carapace-session-abc") == "carapace-session-abc"


def test_sanitize_pod_name_underscore():
    assert _sanitize_pod_name("carapace_session_abc") == "carapace-session-abc"


def test_sanitize_pod_name_truncate():
    long_name = "a" * 100
    assert len(_sanitize_pod_name(long_name)) == 63


def test_sanitize_pod_name_strips_hyphens():
    assert _sanitize_pod_name("--abc--") == "abc"


# --- _default_command ---


def test_default_command_none():
    assert _default_command(None) == ["sh", "-c", "echo 'carapace sandbox ready' && exec sleep infinity"]


def test_default_command_string():
    assert _default_command("echo hello") == ["bash", "-c", "echo hello"]


def test_default_command_list():
    assert _default_command(["sleep", "infinity"]) == ["sleep", "infinity"]


# --- _standard_labels ---


def test_standard_labels():
    labels = _standard_labels("carapace", "dev-wt")
    assert labels["carapace.instance"] == "dev-wt"
    assert labels["app"] == "carapace-sandbox"
    assert labels["app.kubernetes.io/component"] == "sandbox"
    assert labels["app.kubernetes.io/managed-by"] == "carapace-server"


def test_sandboxes_kr8s_plural_matches_crd():
    """kr8s defaults plural to kind.lower() + 's', which yields sandboxess for kind Sandboxes."""
    assert _Sandboxes.plural == "sandboxes"
    assert _Sandboxes.endpoint == "sandboxes"


# --- _mount_to_subpath ---


def test_mount_to_subpath():
    rt = _make_runtime(data_dir="/data")
    mount = Mount(source="/data/cache", target="/workspace/cache", read_only=True)
    assert rt._mount_to_subpath(mount) == "cache"


def test_mount_to_subpath_nested():
    rt = _make_runtime(data_dir="/data")
    mount = Mount(source="/data/sessions/abc/workspace/skills", target="/workspace/skills")
    assert rt._mount_to_subpath(mount) == "sessions/abc/workspace/skills"


def test_mount_to_subpath_outside_data_dir():
    rt = _make_runtime(data_dir="/data")
    mount = Mount(source="/other/path", target="/workspace/other")
    assert rt._mount_to_subpath(mount) == "/other/path"


# --- _build_pod_dict ---


def test_build_pod_dict_basic():
    rt = _make_runtime()
    config = ContainerConfig(
        image="sandbox:latest",
        name="carapace-sandbox-test123",
        labels={"carapace.session": "test123"},
        mounts=[
            Mount(source="/data/cache", target="/workspace/cache", read_only=True),
            Mount(source="/data/sessions/s1/workspace/skills", target="/workspace/skills"),
        ],
        network="carapace-sandbox",
        command=["sleep", "infinity"],
    )
    pod = rt._build_pod_dict(config)

    assert pod["metadata"]["name"] == "carapace-sandbox-test123"
    assert pod["metadata"]["namespace"] == "carapace"

    container = pod["spec"]["containers"][0]
    assert container["image"] == "sandbox:latest"
    assert container["command"] == ["sleep", "infinity"]

    assert pod["spec"]["restartPolicy"] == "Always"
    assert pod["spec"]["automountServiceAccountToken"] is False

    # Standard labels merged with config labels
    labels = pod["metadata"]["labels"]
    assert labels["app"] == "carapace-sandbox"
    assert labels["app.kubernetes.io/component"] == "sandbox"
    assert labels["carapace.session"] == "test123"

    # Volume mounts use subPath from PVC
    vmounts = container["volumeMounts"]
    assert len(vmounts) == 2
    assert vmounts[0]["subPath"] == "cache"
    assert vmounts[0].get("readOnly") is True
    assert vmounts[1]["subPath"] == "sessions/s1/workspace/skills"

    # Single PVC volume
    volumes = pod["spec"]["volumes"]
    assert len(volumes) == 1
    assert volumes[0]["persistentVolumeClaim"]["claimName"] == "carapace-data"


def test_build_pod_dict_string_command():
    rt = _make_runtime()
    config = ContainerConfig(
        image="sandbox:latest",
        name="test",
        network=None,
        command="echo hello",
    )
    pod = rt._build_pod_dict(config)
    assert pod["spec"]["containers"][0]["command"] == ["bash", "-c", "echo hello"]


def test_build_pod_dict_no_command():
    rt = _make_runtime()
    config = ContainerConfig(
        image="sandbox:latest",
        name="test",
        network=None,
    )
    pod = rt._build_pod_dict(config)
    assert pod["spec"]["containers"][0]["command"] == [
        "sh",
        "-c",
        "echo 'carapace sandbox ready' && exec sleep infinity",
    ]


def test_build_pod_dict_security_context():
    rt = _make_runtime()
    config = ContainerConfig(image="sandbox:latest", name="test", network=None)
    pod = rt._build_pod_dict(config)
    sc = pod["spec"]["containers"][0]["securityContext"]
    assert sc["allowPrivilegeEscalation"] is False
    assert sc["capabilities"]["drop"] == ["ALL"]


# --- _build_statefulset_dict ---


def test_build_statefulset_dict():
    rt = _make_runtime()
    config = SandboxConfig(
        name="carapace-sandbox-abc",
        sandbox_id="abc",
        session_id="abc",
        image="sandbox:latest",
        labels={"carapace.session": "abc", "carapace.managed": "true"},
    )
    sts = rt._build_statefulset_dict(config)

    assert sts["kind"] == "StatefulSet"
    assert sts["metadata"]["name"] == "carapace-sandbox-abc"

    # Retention policy
    policy = sts["spec"]["persistentVolumeClaimRetentionPolicy"]
    assert policy["whenDeleted"] == "Delete"
    assert policy["whenScaled"] == "Retain"

    # volumeClaimTemplate
    templates = sts["spec"]["volumeClaimTemplates"]
    assert len(templates) == 1
    assert templates[0]["metadata"]["name"] == "session-data"
    assert templates[0]["spec"]["accessModes"] == ["ReadWriteOnce"]

    # Container mounts /workspace and /tmp from the same PVC via subPaths
    container = sts["spec"]["template"]["spec"]["containers"][0]
    assert {"name": "session-data", "mountPath": "/workspace", "subPath": "workspace"} in container["volumeMounts"]
    assert {"name": "session-data", "mountPath": "/tmp", "subPath": "tmp"} in container["volumeMounts"]


def test_sandbox_pods_resolve_no_names():
    rt = _make_runtime()
    pod = rt._build_pod_dict(ContainerConfig(image="sandbox:latest", name="test", network=None))
    sts = rt._build_statefulset_dict(
        SandboxConfig(name="carapace-sandbox-abc", sandbox_id="abc", session_id="abc", image="sandbox:latest")
    )

    for pod_spec in (pod["spec"], sts["spec"]["template"]["spec"]):
        assert pod_spec["dnsPolicy"] == "None"
        assert pod_spec["dnsConfig"] == {"nameservers": ["127.0.0.1"]}


# --- create ---


@pytest.mark.asyncio
async def test_create_calls_api():
    rt = _make_runtime()

    mock_pod_instance = AsyncMock()

    async def _fake_pod(*args, **kwargs):
        return mock_pod_instance

    rt._ensure_api = AsyncMock()
    rt._get_sandbox_owner = AsyncMock(return_value=None)
    rt._delete_pod_if_exists = AsyncMock()
    rt._wait_for_running = AsyncMock()

    with patch("carapace.sandbox.kubernetes.Pod", side_effect=_fake_pod):
        config = ContainerConfig(
            image="sandbox:latest",
            name="carapace-sandbox-abc",
            network="carapace-sandbox",
            command=["sleep", "infinity"],
        )
        container_id = await rt.create(config)

    assert container_id == "carapace-sandbox-abc"
    mock_pod_instance.create.assert_called_once()
    rt._wait_for_running.assert_called_once()


# --- is_running ---


@pytest.mark.asyncio
async def test_is_running_true():
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()

    mock_pod = MagicMock()
    mock_pod.status.phase = "Running"
    mock_pod.raw = _pod_raw({"running": {}})

    with patch("carapace.sandbox.kubernetes.Pod") as mock_pod_cls:
        mock_pod_cls.get = AsyncMock(return_value=mock_pod)
        assert await rt.is_running("test-pod") is True


@pytest.mark.asyncio
async def test_a_pod_whose_container_waits_for_its_restart_is_not_running():
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()
    pod = MagicMock()
    pod.status.phase = "Running"
    pod.raw = _pod_raw({"waiting": {"reason": "CrashLoopBackOff"}})

    with patch("carapace.sandbox.kubernetes.Pod.get", AsyncMock(return_value=pod)):
        assert await rt.is_running("test-pod") is False
        # The dead container's log still has the ready marker.
        assert await rt.logs("test-pod", tail=None) == "(waiting for sandbox container)"
        pod.logs.assert_not_called()
        # For troubleshooting, its last lines are what one wants to see.
        pod.logs = MagicMock(return_value=_lines("out of memory"))
        assert await rt.logs("test-pod", tail=40) == "out of memory"


@pytest.mark.asyncio
async def test_is_running_false():
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()

    mock_pod = MagicMock()
    mock_pod.status.phase = "Pending"

    with patch("carapace.sandbox.kubernetes.Pod") as mock_pod_cls:
        mock_pod_cls.get = AsyncMock(return_value=mock_pod)
        assert await rt.is_running("test-pod") is False


# --- get_ip ---


# --- measure_workspace_usage ---


@pytest.mark.asyncio
async def test_measure_workspace_usage_uses_df_used_bytes():
    rt = _make_runtime()
    rt.is_running = AsyncMock(return_value=True)
    rt.exec = AsyncMock(return_value=ExecResult(stderr="", stdout="1048576\n", exit_code=0, output="1048576\n"))

    used_bytes = await rt.measure_workspace_usage("sess-1", "test-pod")

    assert used_bytes == 1_048_576
    rt.exec.assert_awaited_once_with(
        "test-pod",
        "df -B1 --output=used /workspace 2>/dev/null | tail -n 1",
        timeout=30,
    )


@pytest.mark.asyncio
async def test_measure_workspace_usage_returns_none_when_not_running():
    rt = _make_runtime()
    rt.is_running = AsyncMock(return_value=False)
    rt.exec = AsyncMock()

    used_bytes = await rt.measure_workspace_usage("sess-1", "test-pod")

    assert used_bytes is None
    rt.exec.assert_not_awaited()


# --- remove ---


@pytest.mark.asyncio
async def test_remove():
    rt = _make_runtime()
    rt._delete_pod_if_exists = AsyncMock()
    await rt.remove("test-pod")
    rt._delete_pod_if_exists.assert_called_once_with("test-pod")


# --- resolve_self_network_name ---


@pytest.mark.asyncio
async def test_resolve_self_network_name_noop():
    rt = _make_runtime()
    assert await rt.resolve_self_network_name("carapace-sandbox") == "carapace-sandbox"


# --- image_exists ---


def test_image_exists_always_true():
    rt = _make_runtime()
    assert rt.image_exists("any:tag") is True


# --- get_host_ip ---


@pytest.mark.asyncio
async def test_get_host_ip_resolves_the_configured_server_service(monkeypatch):
    rt = _make_runtime(namespace="agents")
    rt._server_service = "my-release"
    resolved: list[str] = []

    def _resolve(name: str) -> str:
        resolved.append(name)
        return "10.43.0.100"

    monkeypatch.setattr("carapace.sandbox.kubernetes.socket.gethostbyname", _resolve)

    assert await rt.get_host_ip("any-network") == "10.43.0.100"
    assert resolved == ["my-release.agents.svc"]


@pytest.mark.asyncio
async def test_get_host_ip_fails_loudly_when_the_service_does_not_resolve(monkeypatch):
    rt = _make_runtime()

    def _fail(_name: str) -> str:
        raise socket.gaierror("Name or service not known")

    monkeypatch.setattr("carapace.sandbox.kubernetes.socket.gethostbyname", _fail)

    with pytest.raises(RuntimeError, match=r"carapace\.carapace\.svc"):
        await rt.get_host_ip("any-network")


def test_kubernetes_runtime_requires_the_server_service(tmp_path: Path):
    config = Config(sandbox=ConfigSandbox(runtime="kubernetes"))

    with pytest.raises(ValueError, match="CARAPACE_SANDBOX_K8S_SERVER_SERVICE"):
        _create_sandbox_runtime(config, tmp_path)


# --- StatefulSet lifecycle ---


@pytest.mark.asyncio
async def test_create_sandbox_calls_api():
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()
    rt._get_sandbox_owner = AsyncMock(return_value=None)
    rt._delete_sts_if_exists = AsyncMock()

    mock_sts_instance = AsyncMock()

    async def _fake_sts(*args, **kwargs):
        return mock_sts_instance

    with patch("carapace.sandbox.kubernetes.StatefulSet", side_effect=_fake_sts):
        config = SandboxConfig(
            name="carapace-sandbox-abc",
            sandbox_id="abc",
            session_id="abc",
            image="sandbox:latest",
            labels={"carapace.session": "abc"},
        )
        pod_name = await rt.create_sandbox(config)

    assert pod_name == "carapace-sandbox-abc-0"
    mock_sts_instance.create.assert_called_once()


_COMMAND = ["sh", "-c", "echo 'carapace sandbox ready' && exec sleep infinity"]
# What sandboxes created for their session ran before the image dropped the script.
_OLD_COMMAND = ["sh", "-c", "setup-proxy.sh && echo 'carapace sandbox ready' && exec sleep infinity"]


def _scalable_statefulset(*, replicas: int, image: str, command: list[str] = _COMMAND) -> AsyncMock:
    sts = AsyncMock()
    sts.name = "carapace-sandbox-abc"
    sts.replicas = replicas
    sts.raw = {
        "spec": {
            "replicas": replicas,
            "template": {"spec": {"containers": [{"name": "sandbox", "image": image, "command": command}]}},
        }
    }
    return sts


async def _resume(sts: AsyncMock, image: str, *, resources: dict | None = None) -> None:
    rt = _make_runtime()
    rt._resource_spec = resources
    rt._ensure_api = AsyncMock()
    with patch("carapace.sandbox.kubernetes.StatefulSet") as mock_sts_cls:
        mock_sts_cls.get = AsyncMock(return_value=sts)
        await rt.resume_sandbox("carapace-sandbox-abc", image, _COMMAND)


def test_every_replacement_pod_checks_egress_without_access_to_the_workspace():
    rt = _make_runtime()
    config = SandboxConfig(name="sandbox-abc", sandbox_id="abc", session_id="abc", image="sandbox:1")
    assert "initContainers" not in rt._build_statefulset_dict(config)["spec"]["template"]["spec"]
    rt.egress_probe = probe_env("10.0.0.2", 3128, "nameserver 10.96.0.10")
    spec = rt._build_statefulset_dict(config)["spec"]["template"]["spec"]
    (gate,) = spec["initContainers"]
    assert gate["image"] == spec["containers"][0]["image"]
    assert not gate.get("volumeMounts")
    assert {e["name"]: e["value"] for e in gate["env"]} == rt.egress_probe
    assert gate["terminationMessagePolicy"] == "FallbackToLogsOnError"
    pod = rt._build_pod_dict(ContainerConfig(image=config.image, name=config.name, network=None))
    assert pod["spec"]["initContainers"] == [gate]


@pytest.mark.asyncio
@pytest.mark.parametrize("replicas", [0, 1])
async def test_pre_upgrade_sandbox_needs_a_gated_replacement(replicas):
    rt = _make_runtime()
    rt.egress_probe = probe_env("10.0.0.2", 3128, "")
    rt._ensure_api = AsyncMock()
    sts = _scalable_statefulset(replicas=replicas, image="sandbox:1")
    rt._get_statefulset = AsyncMock(return_value=sts)
    pod = MagicMock()
    pod.raw = _pod_raw({"running": {}}) | {"spec": sts.raw["spec"]["template"]["spec"]}
    pod.status.phase = "Running"
    with patch("carapace.sandbox.kubernetes.Pod.get", AsyncMock(return_value=pod)):
        assert not await rt.is_running("sandbox-abc-0")
    await rt.resume_sandbox("sandbox-abc", "sandbox:1", _COMMAND)
    (operation,) = sts.patch.await_args.args[0]
    assert operation["path"] == "/spec/template/spec/initContainers"
    assert operation["value"][0]["name"] == "egress-check"
    sts.scale.assert_awaited_once_with(1)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["state", "lastState"])
async def test_failed_init_reports_the_leak_even_when_kubelet_is_retrying(state):
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()
    pod = MagicMock()
    pod.status.phase = "Pending"
    failure = {"exitCode": 1, "message": "Sandbox egress self-test failed: DNS lookup of example.com succeeded"}
    pod.raw = {
        "spec": {"initContainers": [{"name": "egress-check"}]},
        "status": {"initContainerStatuses": [{"name": "egress-check", state: {"terminated": failure}}]},
    }
    with (
        patch("carapace.sandbox.kubernetes.Pod.get", AsyncMock(return_value=pod)),
        pytest.raises(SandboxStartupError, match=r"DNS lookup.*NetworkPolicy"),
    ):
        await rt.logs("sandbox-abc-0", tail=None)


@pytest.mark.asyncio
async def test_resume_sandbox_switches_scaled_down_statefulset_to_configured_image():
    sts = _scalable_statefulset(replicas=0, image="sandbox:1")

    await _resume(sts, "sandbox:2")

    sts.patch.assert_awaited_once_with(
        [{"op": "replace", "path": "/spec/template/spec/containers/0/image", "value": "sandbox:2"}],
        type="json",
    )
    sts.scale.assert_awaited_once_with(1)


@pytest.mark.asyncio
async def test_resume_sandbox_switches_a_scaled_down_statefulset_off_a_command_the_image_lost():
    # Its pod would crash-loop on `setup-proxy.sh: not found` in the new image.
    sts = _scalable_statefulset(replicas=0, image="sandbox:1", command=_OLD_COMMAND)

    await _resume(sts, "sandbox:2")

    sts.patch.assert_awaited_once_with(
        [
            {"op": "replace", "path": "/spec/template/spec/containers/0/image", "value": "sandbox:2"},
            {"op": "replace", "path": "/spec/template/spec/containers/0/command", "value": _COMMAND},
        ],
        type="json",
    )
    sts.scale.assert_awaited_once_with(1)


@pytest.mark.asyncio
@pytest.mark.parametrize("replicas", [0, 1])
async def test_resume_sandbox_takes_the_env_with_the_token_off_a_scaled_down_statefulset(replicas: int):
    sts = _scalable_statefulset(replicas=replicas, image="sandbox:1")
    (container,) = sts.raw["spec"]["template"]["spec"]["containers"]
    container["env"] = [{"name": "HTTP_PROXY", "value": "http://sess-1:t0k3n@10.0.0.2:3128"}]

    await _resume(sts, "sandbox:1")

    if replicas:
        # A template patch would restart the running pod.
        sts.patch.assert_not_awaited()
    else:
        sts.patch.assert_awaited_once_with(
            [{"op": "remove", "path": "/spec/template/spec/containers/0/env"}], type="json"
        )
    sts.scale.assert_awaited_once_with(1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replicas", "template_image"),
    [
        pytest.param(0, "sandbox:2", id="image-already-current"),
        pytest.param(1, "sandbox:1", id="replica-still-present"),
    ],
)
async def test_resume_sandbox_keeps_template_image(replicas: int, template_image: str):
    sts = _scalable_statefulset(
        replicas=replicas, image=template_image, command=_COMMAND if replicas == 0 else _OLD_COMMAND
    )

    await _resume(sts, "sandbox:2")

    sts.patch.assert_not_awaited()
    sts.scale.assert_awaited_once_with(1)


_OLD_RESOURCES = {"limits": {"memory": "512Mi", "cpu": "1"}}
_NEW_RESOURCES = {"limits": {"memory": "768Mi", "cpu": "2"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("in_template", "configured", "operation"),
    [
        pytest.param(_OLD_RESOURCES, _NEW_RESOURCES, {"op": "replace", "value": _NEW_RESOURCES}, id="changed"),
        pytest.param(None, _NEW_RESOURCES, {"op": "add", "value": _NEW_RESOURCES}, id="newly-set"),
        pytest.param(_OLD_RESOURCES, None, {"op": "replace", "value": {}}, id="no-longer-set"),
        pytest.param(_NEW_RESOURCES, _NEW_RESOURCES, None, id="already-current"),
        pytest.param({}, None, None, id="never-set"),
    ],
)
async def test_resume_sandbox_gives_a_scaled_down_statefulset_the_configured_resources(
    in_template: dict | None, configured: dict | None, operation: dict | None
):
    sts = _scalable_statefulset(replicas=0, image="sandbox:1")
    if in_template is not None:
        sts.raw["spec"]["template"]["spec"]["containers"][0]["resources"] = in_template

    await _resume(sts, "sandbox:1", resources=configured)

    if operation is None:
        sts.patch.assert_not_awaited()
    else:
        sts.patch.assert_awaited_once_with(
            [operation | {"path": "/spec/template/spec/containers/0/resources"}], type="json"
        )
    sts.scale.assert_awaited_once_with(1)


@pytest.mark.asyncio
async def test_resume_sandbox_keeps_the_resources_of_a_running_sandbox():
    sts = _scalable_statefulset(replicas=1, image="sandbox:1")
    sts.raw["spec"]["template"]["spec"]["containers"][0]["resources"] = _OLD_RESOURCES

    await _resume(sts, "sandbox:1", resources=_NEW_RESOURCES)

    sts.patch.assert_not_awaited()


def test_the_runtime_names_only_the_limits_that_are_configured():
    configured = KubernetesRuntime(server_service="carapace", instance="default", resource_limits_memory="512Mi")
    assert configured.resource_limits == ResourceLimits(memory="512Mi", cpu=None)
    assert KubernetesRuntime(server_service="carapace", instance="default").resource_limits == ResourceLimits()


@pytest.mark.asyncio
async def test_exec_too_long_for_url_returns_tool_error() -> None:
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()
    pod = MagicMock()
    pod.exec = AsyncMock(side_effect=httpx.InvalidURL("URL component 'query' too long"))

    with patch("carapace.sandbox.kubernetes.Pod.get", AsyncMock(return_value=pod)):
        result = await rt.exec("carapace-sandbox-abc-0", "echo " + "x" * 70000)

    assert result.exit_code == 126
    assert "command too long" in result.output


@pytest.mark.asyncio
@pytest.mark.parametrize("stdin", [None, b"payload"])
@pytest.mark.parametrize("exit_code", [0, 1, -1])
async def test_the_env_of_an_exec_shows_neither_in_its_command_nor_in_the_log(
    exit_code: int, stdin: bytes | None
) -> None:
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()
    rt._exec_with_stdin = AsyncMock(
        return_value=(b"ok", b"diagnostics", exit_code), side_effect=TimeoutError if exit_code == -1 else None
    )
    pod = MagicMock()

    with (
        patch("carapace.sandbox.kubernetes.Pod.get", AsyncMock(return_value=pod)),
        patch("carapace.sandbox.kubernetes.logger.debug") as debug_log,
        patch("carapace.sandbox.kubernetes.logger.warning") as warning_log,
    ):
        result = await rt.exec(
            "carapace-sandbox-abc-0",
            "weather --daily",
            env={"HA_ACCESS_TOKEN": "secret"},
            workdir="/workspace",
            stdin=stdin,
        )

    assert result.exit_code == exit_code
    assert all("secret" not in call.args[0] for call in debug_log.call_args_list + warning_log.call_args_list)
    if exit_code == -1:
        assert "timed out" in result.output
        assert result.stdout == ""
    else:
        assert result.output == "ok\n[stderr] diagnostics"
        assert result.stdout == "ok"
    pod.exec.assert_not_called()
    (_api, _pod, command, sent) = rt._exec_with_stdin.await_args.args
    assert "HA_ACCESS_TOKEN" not in str(command)
    assert "secret" not in str(command)
    assert command[-1] == "cd /workspace && weather --daily"
    assert sent == b"HA_ACCESS_TOKEN=secret\0\0" + (stdin or b"")


def _run_with_env(shell_cmd: str, env: dict[str, str], stdin: bytes | None) -> subprocess.CompletedProcess[bytes]:
    command, sent = _with_env_on_stdin(shell_cmd, env, stdin)
    # The Nix build sandbox has no /bin/bash; take bash from PATH.
    bash = cast(str, BASH)
    return subprocess.run(
        [part.replace("/bin/bash", bash) for part in command], input=sent, env={}, capture_output=True, check=False
    )


@needs_bash
def test_a_command_gets_its_env_from_stdin_unchanged() -> None:
    env = {
        "HTTP_PROXY": "http://sess-1:t0k3n@10.0.0.2:3128",
        "NIX_CONFIG": "substituters = http://cache\nconnect-timeout = 5\n",
        "GIT_AUTHOR_NAME": """Zoë "Z" O'Neil $(id) `id` \\ $HOME""",
        "EMPTY": "",
        "EQUALS": " a=b=c ",
    }

    result = _run_with_env(f"for v in {' '.join(env)}; do printf '%s=%s\\0' $v \"${{!v}}\"; done; exit 7", env, None)

    assert result.returncode == 7
    assert result.stderr == b""
    assert result.stdout.decode() == "".join(f"{name}={value}\0" for name, value in env.items())
    # Exported, not only set in the shell.
    assert b"NIX_CONFIG=substituters" in _run_with_env(cast(str, shutil.which("env")), env, None).stdout


@needs_bash
@pytest.mark.parametrize("payload", [b"", b"\0\0A=1\0\n", bytes(range(256)) * 4096])
def test_what_follows_the_env_on_stdin_is_the_commands(payload: bytes) -> None:
    cat = cast(str, shutil.which("cat"))

    result = _run_with_env(f'printf "$TOKEN:"; exec {cat}', {"TOKEN": "t0k3n"}, payload)

    assert result.stdout == b"t0k3n:" + payload


@needs_bash
def test_a_command_without_stdin_finds_no_pipe_there() -> None:
    # ripgrep, for one, searches a pipe on stdin instead of the working directory.
    probe = "[[ -p /dev/stdin ]] && echo pipe || echo none"

    assert _run_with_env(probe, {"A": "1"}, None).stdout == b"none\n"
    assert _run_with_env(probe, {"A": "1"}, b"").stdout == b"pipe\n"


@needs_bash
def test_a_command_does_not_run_with_part_of_its_env() -> None:
    command, sent = _with_env_on_stdin("echo ran", {"HTTP_PROXY": "http://proxy", "NO_PROXY": "localhost"}, None)
    command = [part.replace("/bin/bash", cast(str, BASH)) for part in command]

    result = subprocess.run(command, input=sent[:-2], capture_output=True, check=False)

    assert (result.returncode, result.stdout) == (1, b"")


def _status_frame(message: str) -> bytes:
    return b"\x03" + json.dumps({"status": "Failure", "message": message, "details": {"causes": []}}).encode()


@asynccontextmanager
async def _exec_server(
    *frames: bytes, drop_connection: bool = False, refuse_upgrade: HTTPStatus | None = None
) -> AsyncIterator[MagicMock]:
    """An API whose exec websocket, spoken by httpx-ws itself, answers with *frames* and closes.

    With *drop_connection* the TCP connection ends without a close frame; *refuse_upgrade* answers with that HTTP
    status instead of a websocket.
    """

    def process_request(connection: ServerConnection, _request: Request) -> Response | None:
        return None if refuse_upgrade is None else connection.respond(refuse_upgrade, "refused")

    async def answer(websocket: ServerConnection) -> None:
        for frame in frames:
            await websocket.send(frame)
        if drop_connection:
            websocket.transport.abort()

    subprotocols = [Subprotocol(EXEC_V5_PROTOCOL)]
    async with (
        serve(answer, "127.0.0.1", 0, subprotocols=subprotocols, process_request=process_request) as server,
        httpx.AsyncClient() as client,
    ):
        port = server.sockets[0].getsockname()[1]
        api = MagicMock()
        api.open_websocket = lambda **_kwargs: aconnect_ws(
            f"ws://127.0.0.1:{port}", client, subprotocols=[EXEC_V5_PROTOCOL]
        )
        yield api


async def _exec_with_env(api: MagicMock) -> ExecResult:
    rt = _make_runtime()
    rt._ensure_api = AsyncMock(return_value=api)
    with patch("carapace.sandbox.kubernetes.Pod.get", AsyncMock(return_value=MagicMock(raw=_pod_raw(_RUNNING)))):
        return await rt.exec("sandbox-abc-0", "ls", env={"A": "1"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error"),
    [(HTTPStatus.INTERNAL_SERVER_ERROR, ContainerGoneError), (HTTPStatus.FORBIDDEN, WebSocketUpgradeError)],
)
async def test_a_refused_upgrade_of_an_exec_with_env_means_the_container_is_gone_only_on_a_500(
    status: HTTPStatus, error: type[Exception]
) -> None:
    """Since Kubernetes 1.36 the kubelet itself answers the upgrade."""
    async with _exec_server(refuse_upgrade=status) as api:
        with pytest.raises(error):
            await _exec_with_env(api)


@pytest.mark.asyncio
async def test_a_refusal_in_the_status_frame_means_the_container_is_gone() -> None:
    """Up to Kubernetes 1.35 the API server accepts the websocket before it asks the kubelet."""
    refusal = 'Internal error occurred: unable to upgrade connection: container not found ("sandbox")'
    async with _exec_server(b"\x01", _status_frame(refusal)) as api:
        with pytest.raises(ContainerGoneError):
            await _exec_with_env(api)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("frames", "drop_connection"),
    [
        pytest.param([b"\x01out", _status_frame("Internal error occurred: unexpected EOF")], False, id="no exit code"),
        pytest.param([b"\x01out"], False, id="closed before the status"),
        pytest.param([b"\x01out"], True, id="connection lost"),
        pytest.param([b"\x04resize"], False, id="unknown channel"),
    ],
)
async def test_an_exec_with_env_that_breaks_off_is_unfinished_and_does_not_run_again(
    frames: list[bytes], drop_connection: bool, monkeypatch
) -> None:
    monkeypatch.setattr(KubernetesRuntime, "_container_death", AsyncMock(return_value=None))
    async with _exec_server(*frames, drop_connection=drop_connection) as api:
        result = await _exec_with_env(api)

    assert (result.exit_code, result.output, result.stderr) == (1, "Error: exec protocol error", None)


_RUNNING = {"running": {}}
_OOM_KILLED = {"terminated": {"reason": "OOMKilled", "exitCode": 137, "containerID": "c1"}}
_REFUSED = WebSocketUpgradeError(httpx.Response(500))
_OK = (b"", b"", 0)


_KILLED_COMMAND = (b"building\n", b"", 137)


async def _run_dying_command(
    monkeypatch, *, check: object, after: list[object], ended: object = _KILLED_COMMAND
) -> ExecResult:
    """A command that ends as *ended* says. *check* is what the exec that looks for its container gives, *after* what
    the API server then says about the pod, the last one from there on."""
    monkeypatch.setattr("carapace.sandbox.kubernetes._DEATH_REPORT_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr("carapace.sandbox.kubernetes._DEATH_REPORT_POLL_SECONDS", 0.001)
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()
    rt.resource_limits = ResourceLimits(memory="2Gi")
    rt._exec_with_stdin = AsyncMock(side_effect=[ended, check])
    pod = MagicMock(raw=_pod_raw(_RUNNING))
    answers = iter([pod, *(MagicMock(raw=answer) if isinstance(answer, dict) else answer for answer in after)])
    last: object = None

    async def get(*_args: object, **_kwargs: object) -> object:
        nonlocal last
        last = next(answers, last)
        if isinstance(last, Exception):
            raise last
        return last

    with patch("carapace.sandbox.kubernetes.Pod.get", get):
        # With an env, like every command of the agent.
        result = await rt.exec("sandbox-abc-0", "nix flake check", env={"A": "1"})
    # The command and the check: whatever became of that one, the command ran once.
    assert rt._exec_with_stdin.await_count == 2
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "check",
    [
        pytest.param(_REFUSED, id="no container"),
        pytest.param(_OK, id="already the next container"),
        pytest.param(
            ExceptionGroup("task group", [ExecProtocolError("exec failed without an exit code")]),
            id="not started in the dying container",
        ),
        pytest.param(ExceptionGroup("task group", [WebSocketDisconnect(code=1011)]), id="connection dropped"),
        pytest.param((b"", b"", 137), id="killed as well"),
        pytest.param(TimeoutError(), id="no answer"),
    ],
)
@pytest.mark.parametrize(
    "died",
    [
        pytest.param(_pod_raw(_OOM_KILLED), id="dead"),
        pytest.param(_pod_raw(_RUNNING, container_id="c2", last_state=_OOM_KILLED), id="restarted"),
    ],
)
async def test_an_exec_whose_container_died_says_why(check: object, died: dict, monkeypatch) -> None:
    result = await _run_dying_command(monkeypatch, check=check, after=[died])

    assert (result.exit_code, result.stdout) == (137, "building\n")
    assert result.container_died == "it ran out of memory (limit 2Gi)"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("after", "reason"),
    [(_pod_raw(_OOM_KILLED), "it ran out of memory (limit 2Gi)"), (_pod_raw(_RUNNING), None)],
)
async def test_an_exec_that_breaks_off_says_whether_its_container_died(
    after: dict, reason: str | None, monkeypatch
) -> None:
    broken_off = ExecProtocolError("exec websocket closed before the status frame")
    result = await _run_dying_command(monkeypatch, ended=broken_off, check=_OK, after=[after])

    assert (result.exit_code, result.output, result.stderr) == (1, "Error: exec protocol error", None)
    assert result.container_died == reason


@pytest.mark.asyncio
async def test_a_check_that_fails_inside_the_real_websocket_client_counts_as_no_exec() -> None:
    """httpx-ws decides how an error inside an open socket arrives, so its own client raises it here."""
    async with _exec_server(_status_frame("can't start")) as api:
        assert await _make_runtime()._takes_exec(api, MagicMock(raw=_pod_raw(_RUNNING))) is False


@pytest.mark.asyncio
async def test_the_cause_of_death_may_arrive_late(monkeypatch) -> None:
    after = [_pod_raw(_RUNNING), kr8s.ServerError("busy"), _pod_raw(_OOM_KILLED)]

    result = await _run_dying_command(monkeypatch, check=_REFUSED, after=after)

    assert result.container_died == "it ran out of memory (limit 2Gi)"


_EVICTED = {
    "metadata": {"uid": "pod-1"},
    "spec": {},
    "status": {"reason": "Evicted", "message": "low on ephemeral-storage"},
}
_KILLED = {"terminated": {"reason": "Error", "exitCode": 137, "containerID": "c1"}}
# Of a container before the one that ran the command.
_EARLIER_DEATH = {"terminated": {"reason": "OOMKilled", "exitCode": 137, "containerID": "c0"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("after", "reason"),
    [
        (_pod_raw(_KILLED), "Error, exit code 137"),
        (_pod_raw({"waiting": {}}, last_state=_EARLIER_DEATH), "Kubernetes gave no reason"),
        (_EVICTED, "its pod was evicted (low on ephemeral-storage)"),
        (kr8s.NotFoundError("gone"), "its pod was deleted"),
        (_pod_raw(_RUNNING, uid="pod-2"), "its pod was deleted"),
        (kr8s.ServerError("busy"), "Kubernetes gave no reason"),
    ],
)
async def test_the_other_ways_a_container_dies(after: object, reason: str, monkeypatch) -> None:
    result = await _run_dying_command(monkeypatch, check=_REFUSED, after=[after])

    assert result.container_died == reason


@pytest.mark.asyncio
@pytest.mark.parametrize("check", [_OK, TimeoutError()])
async def test_a_killed_command_in_a_live_container_is_an_ordinary_failure(check: object, monkeypatch) -> None:
    result = await _run_dying_command(monkeypatch, check=check, after=[_pod_raw(_RUNNING)])

    assert result.container_died is None


@pytest.mark.asyncio
async def test_output_cut_off_inside_a_character_is_kept() -> None:
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()
    pod = MagicMock()
    pod.exec = AsyncMock(return_value=MagicMock(stdout="größe".encode()[:3], stderr=b"\xe2\x9c", returncode=1))

    with patch("carapace.sandbox.kubernetes.Pod.get", AsyncMock(return_value=pod)):
        result = await rt.exec("sandbox-abc-0", "nix build")

    assert (result.stdout, result.stderr) == ("gr\ufffd", "\ufffd")


@pytest.mark.asyncio
@pytest.mark.parametrize(("status_code", "error"), [(500, ContainerGoneError), (403, WebSocketUpgradeError)])
async def test_a_refused_exec_means_the_container_is_gone_only_on_a_500(status_code: int, error: type) -> None:
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()
    pod = MagicMock(raw=_pod_raw({"running": {}}))
    pod.exec = AsyncMock(side_effect=WebSocketUpgradeError(httpx.Response(status_code)))

    with patch("carapace.sandbox.kubernetes.Pod.get", AsyncMock(return_value=pod)), pytest.raises(error):
        await rt.exec("sandbox-abc-0", "ls")


@pytest.mark.asyncio
async def test_destroy_sandbox():
    rt = _make_runtime()
    rt._delete_sts_if_exists = AsyncMock()
    rt._delete_session_pvc_if_exists = AsyncMock()
    await rt.destroy_sandbox("abc", "carapace-sandbox-abc", "carapace-sandbox-abc-0")
    rt._delete_sts_if_exists.assert_called_once_with("carapace-sandbox-abc")
    rt._delete_session_pvc_if_exists.assert_called_once_with("carapace-sandbox-abc")


@pytest.mark.asyncio
async def test_destroy_sandbox_not_found():
    rt = _make_runtime()
    rt._delete_sts_if_exists = AsyncMock()
    rt._delete_session_pvc_if_exists = AsyncMock()
    # Should not raise
    await rt.destroy_sandbox("abc", "carapace-sandbox-abc", "carapace-sandbox-abc-0")


def _statefulset(
    name: str,
    labels: dict[str, str],
    *,
    deleting: bool = False,
    image: str = "sandbox:latest",
    replicas: int = 1,
    ready: int = 1,
) -> dict:
    metadata: dict = {"name": name, "labels": labels, "creationTimestamp": "2026-12-01T08:00:00Z"}
    if deleting:
        metadata["deletionTimestamp"] = "2026-10-03T18:57:00Z"
    return {
        "metadata": metadata,
        "spec": {"replicas": replicas, "template": {"spec": {"containers": [{"name": "sandbox", "image": image}]}}},
        "status": {"readyReplicas": ready},
    }


def _listing_runtime(*statefulsets: dict) -> KubernetesRuntime:
    rt = _make_runtime()
    rt._list_statefulsets = AsyncMock(return_value=list(statefulsets))
    return rt


def _selector(rt: KubernetesRuntime) -> list[str]:
    return rt._list_statefulsets.await_args.args[0].split(",")


@pytest.mark.asyncio
async def test_statefulsets_are_listed_raw_with_the_label_selector() -> None:
    rt = _make_runtime()
    response = MagicMock()
    response.json.return_value = {"items": [_statefulset("carapace-sandbox-sess-1", {"carapace.session": "sess-1"})]}
    calls: list[dict] = []

    @asynccontextmanager
    async def call_api(method: str, **kwargs: object):
        calls.append({"method": method, **kwargs})
        yield response

    api = MagicMock()
    api.call_api = call_api
    rt._ensure_api = AsyncMock(return_value=api)

    items = await rt._list_statefulsets("a=b")

    assert [item["metadata"]["name"] for item in items] == ["carapace-sandbox-sess-1"]
    assert calls == [
        {
            "method": "GET",
            "version": "apps/v1",
            "namespace": rt._namespace,
            "url": "statefulsets",
            "params": {"labelSelector": "a=b"},
        }
    ]


@pytest.mark.asyncio
async def test_list_sandboxes_and_inventory_select_only_this_instance() -> None:
    rt = _listing_runtime()

    await rt.list_sandboxes()
    await rt.list_inventory()

    for call in rt._list_statefulsets.await_args_list:
        assert call.args[0].split(",") == ["app.kubernetes.io/managed-by=carapace-server", "carapace.instance=default"]


@pytest.mark.asyncio
async def test_list_sandboxes_skips_pool_statefulsets() -> None:
    rt = _listing_runtime(
        _statefulset("carapace-sandbox-sess-1", {"carapace.session": "sess-1", "carapace.sandbox": "sess-1"}),
        _statefulset("carapace-sandbox-warm-1", {"carapace.sandbox": "warm-1", "carapace.pool": "true"}),
    )

    assert await rt.list_sandboxes() == {"sess-1": ["carapace-sandbox-sess-1-0"]}


@pytest.mark.asyncio
async def test_list_sandboxes_maps_claimed_warm_by_session_label() -> None:
    # A claimed warm sandbox: pool marker gone, session stamped, sandbox id stable.
    rt = _listing_runtime(
        _statefulset("carapace-sandbox-warm-1", {"carapace.sandbox": "warm-1", "carapace.session": "sess-2"}),
    )

    assert await rt.list_sandboxes() == {"sess-2": ["carapace-sandbox-warm-1-0"]}


@pytest.mark.asyncio
async def test_list_sandboxes_skips_terminating_statefulset_of_failed_claim() -> None:
    # A failed warm claim foreground-deletes the pool StatefulSet, which keeps the
    # session label until its pod is gone, while the cold-created one takes over.
    rt = _listing_runtime(
        _statefulset("carapace-sandbox-sess-1", {"carapace.session": "sess-1", "carapace.sandbox": "sess-1"}),
        _statefulset(
            "carapace-sandbox-pool-bee2abb4b74e",
            {"carapace.session": "sess-1", "carapace.sandbox": "pool-bee2abb4b74e"},
            deleting=True,
        ),
    )

    assert await rt.list_sandboxes() == {"sess-1": ["carapace-sandbox-sess-1-0"]}


@pytest.mark.asyncio
async def test_list_sandboxes_returns_every_live_statefulset_of_a_session() -> None:
    rt = _listing_runtime(
        _statefulset("carapace-sandbox-sess-1", {"carapace.session": "sess-1", "carapace.sandbox": "sess-1"}),
        _statefulset("carapace-sandbox-warm-1", {"carapace.session": "sess-1", "carapace.sandbox": "warm-1"}),
    )

    assert await rt.list_sandboxes() == {"sess-1": ["carapace-sandbox-sess-1-0", "carapace-sandbox-warm-1-0"]}


@pytest.mark.asyncio
async def test_list_inventory_lists_pool_session_and_scaled_down_sandboxes() -> None:
    rt = _listing_runtime(
        _statefulset("carapace-sandbox-pool-aa", {"carapace.sandbox": "pool-aa", "carapace.pool": "true"}),
        _statefulset(
            "carapace-sandbox-pool-hh",
            {"carapace.sandbox": "pool-hh", "carapace.pool": "true", "carapace.hot": "true"},
            ready=0,
        ),
        _statefulset(
            "carapace-sandbox-pool-bb", {"carapace.sandbox": "pool-bb", "carapace.session": "sess-1"}, ready=0
        ),
        _statefulset(
            "carapace-sandbox-sess-2", {"carapace.sandbox": "sess-2", "carapace.session": "sess-2"}, replicas=0, ready=0
        ),
        _statefulset(
            "carapace-sandbox-sess-3", {"carapace.sandbox": "sess-3", "carapace.session": "sess-3"}, deleting=True
        ),
    )

    listings = await rt.list_inventory()

    created = datetime(2026, 12, 1, 8, tzinfo=UTC)
    assert listings == [
        SandboxListing(
            sandbox_id="pool-aa",
            name="carapace-sandbox-pool-aa",
            container_id="carapace-sandbox-pool-aa-0",
            session_id=None,
            pool=True,
            status="running",
            image="sandbox:latest",
            created_at=created,
        ),
        SandboxListing(
            sandbox_id="pool-hh",
            name="carapace-sandbox-pool-hh",
            container_id="carapace-sandbox-pool-hh-0",
            session_id=None,
            pool=True,
            hot=True,
            status="starting",
            image="sandbox:latest",
            created_at=created,
        ),
        SandboxListing(
            sandbox_id="pool-bb",
            name="carapace-sandbox-pool-bb",
            container_id="carapace-sandbox-pool-bb-0",
            session_id="sess-1",
            pool=False,
            status="starting",
            image="sandbox:latest",
            created_at=created,
        ),
        SandboxListing(
            sandbox_id="sess-2",
            name="carapace-sandbox-sess-2",
            container_id="carapace-sandbox-sess-2-0",
            session_id="sess-2",
            pool=False,
            status="scaled_down",
            image="sandbox:latest",
            created_at=created,
        ),
    ]
    assert pool_members(listings) == {
        "pool-aa": PoolSandbox(container_id="carapace-sandbox-pool-aa-0", image="sandbox:latest", running=True),
        "pool-hh": PoolSandbox(
            container_id="carapace-sandbox-pool-hh-0", image="sandbox:latest", hot=True, running=False
        ),
    }


@pytest.mark.asyncio
async def test_claim_warm_sandbox_stamps_session_and_clears_pool() -> None:
    rt = _make_runtime()
    rt._ensure_api = AsyncMock(return_value=object())

    sts = AsyncMock()
    sts.raw = {
        "metadata": {"labels": {"carapace.pool": "true", "carapace.sandbox": "warm-1"}},
        "spec": {"template": {"metadata": {"labels": {"carapace.pool": "true", "carapace.sandbox": "warm-1"}}}},
    }

    with patch("carapace.sandbox.kubernetes.StatefulSet") as mock_sts_cls:
        mock_sts_cls.get = AsyncMock(return_value=sts)
        claimed = await rt.claim_warm_sandbox("carapace-sandbox-warm-1", "sess-2")

    assert claimed is True
    patch_doc = sts.patch.await_args.args[0]
    labels = patch_doc["metadata"]["labels"]
    assert labels["carapace.session"] == "sess-2"
    # Merge patch deletes a label only via an explicit null, not by omission.
    assert labels["carapace.pool"] is None
    # The selector (carapace.sandbox) and the pod template must not be touched.
    assert "carapace.sandbox" not in labels
    assert "spec" not in patch_doc


@pytest.mark.asyncio
async def test_claim_warm_sandbox_returns_false_when_not_in_pool() -> None:
    rt = _make_runtime()
    rt._ensure_api = AsyncMock(return_value=object())

    sts = AsyncMock()
    # Already claimed: pool marker is gone, so it is no longer claimable.
    sts.raw = {
        "metadata": {
            "labels": {
                "carapace.sandbox": "warm-1",
                "carapace.session": "sess-1",
            }
        },
    }

    with patch("carapace.sandbox.kubernetes.StatefulSet") as mock_sts_cls:
        mock_sts_cls.get = AsyncMock(return_value=sts)
        claimed = await rt.claim_warm_sandbox("carapace-sandbox-warm-1", "sess-2")

    assert claimed is False
    sts.patch.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_session_pvc_if_exists() -> None:
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()

    mock_pvc = AsyncMock()

    async def _fake_pvc(*args, **kwargs):
        return mock_pvc

    with patch("carapace.sandbox.kubernetes._PersistentVolumeClaim", side_effect=_fake_pvc):
        await rt._delete_session_pvc_if_exists("carapace-sandbox-abc")

    mock_pvc.delete.assert_called_once_with(force=True)


@pytest.mark.asyncio
async def test_delete_session_pvc_if_exists_ignores_not_found() -> None:
    rt = _make_runtime()
    rt._ensure_api = AsyncMock()

    mock_pvc = AsyncMock()
    mock_pvc.delete.side_effect = kr8s.NotFoundError("gone")

    async def _fake_pvc(*args, **kwargs):
        return mock_pvc

    with patch("carapace.sandbox.kubernetes._PersistentVolumeClaim", side_effect=_fake_pvc):
        await rt._delete_session_pvc_if_exists("carapace-sandbox-abc")

    mock_pvc.delete.assert_called_once_with(force=True)


# --- owner resolution ---


@pytest.mark.asyncio
async def test_get_sandbox_owner_prefers_sandboxes():
    rt = _make_runtime()
    rt._want_owner_ref = True
    rt._ensure_api = AsyncMock(return_value=object())

    collection = MagicMock()
    collection.raw = {
        "apiVersion": "carapace.dev/v1alpha1",
        "metadata": {"uid": "collection-uid"},
    }

    with patch("carapace.sandbox.kubernetes._Sandboxes") as sandboxes_cls:
        sandboxes_cls.get = AsyncMock(return_value=collection)
        with patch("carapace.sandbox.kubernetes.Deployment") as deploy_cls:
            deploy_cls.get = AsyncMock()
            owner = await rt._get_sandbox_owner()

    assert owner is not None
    assert owner.kind == "Sandboxes"
    assert owner.name == "carapace-sandboxes"
    deploy_cls.get.assert_not_called()


@pytest.mark.asyncio
async def test_get_sandbox_owner_falls_back_to_deployment():
    rt = _make_runtime()
    rt._want_owner_ref = True
    rt._sandboxes_name = None
    rt._ensure_api = AsyncMock(return_value=object())
    deploy_owner = MagicMock()
    deploy_owner.kind = "Deployment"
    deploy_owner.name = "carapace"
    rt._try_server_deployment_owner = AsyncMock(return_value=deploy_owner)
    owner = await rt._get_sandbox_owner()

    assert owner is not None
    assert owner.kind == "Deployment"
    assert owner.name == "carapace"
    rt._try_server_deployment_owner.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_sandbox_owner_empty_string_uses_deployment():
    rt = _make_runtime()
    rt._want_owner_ref = True
    rt._sandboxes_name = ""
    rt._ensure_api = AsyncMock(return_value=object())

    deploy_owner = MagicMock()
    deploy_owner.kind = "Deployment"
    deploy_owner.name = "carapace"
    rt._try_server_deployment_owner = AsyncMock(return_value=deploy_owner)

    owner = await rt._get_sandbox_owner()

    assert owner is deploy_owner
    rt._try_server_deployment_owner.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_sandbox_owner_raises_if_configured_sandboxes_missing():
    rt = _make_runtime()
    rt._want_owner_ref = True
    rt._ensure_api = AsyncMock(return_value=object())
    rt._try_sandboxes_owner = AsyncMock(return_value=None)
    rt._try_server_deployment_owner = AsyncMock()

    with pytest.raises(RuntimeError, match="Configured Sandboxes owner"):
        await rt._get_sandbox_owner()

    rt._try_server_deployment_owner.assert_not_called()

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from docker.errors import NotFound

from carapace.sandbox.docker import DockerRuntime
from carapace.sandbox.egress_check import SandboxStartupError, probe_env
from carapace.sandbox.runtime import SandboxConfig, SandboxListing, retained_session_ids


def _make_runtime(data_dir: Path | None) -> DockerRuntime:
    with patch.object(DockerRuntime, "__init__", lambda self, **_kw: None):
        runtime = DockerRuntime.__new__(DockerRuntime)
    runtime._client = MagicMock()
    runtime._data_dir = data_dir
    runtime._host_data_dir = None
    runtime._instance = "default"
    runtime._network_name = "carapace-sandbox-default"
    runtime._network_name_cache = {}
    return runtime


@pytest.mark.asyncio
async def test_inspect_sandbox_missing_without_workspace_returns_missing(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    runtime._client.containers.get.side_effect = NotFound("missing")

    inspection = await runtime.inspect_sandbox("sess-1", "carapace-sandbox-sess-1")

    assert inspection.exists is False
    assert inspection.status == "missing"
    assert inspection.storage_present is False


@pytest.mark.asyncio
async def test_inspect_sandbox_missing_with_workspace_returns_scaled_down(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    runtime._client.containers.get.side_effect = NotFound("missing")
    (tmp_path / "sessions" / "sess-1" / "workspace").mkdir(parents=True)

    inspection = await runtime.inspect_sandbox("sess-1", "carapace-sandbox-sess-1")

    assert inspection.exists is False
    assert inspection.status == "scaled_down"
    assert inspection.storage_present is True


@pytest.mark.asyncio
async def test_list_sandboxes_returns_all_managed_containers(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    session_container = MagicMock()
    session_container.id = "container-1"
    session_container.labels = {"carapace.session": "sess-1", "carapace.managed": "true"}
    stale_container = MagicMock()
    stale_container.id = "container-3"
    stale_container.labels = {"carapace.session": "sess-1", "carapace.managed": "true"}
    pool_container = MagicMock()
    pool_container.id = "container-2"
    pool_container.labels = {
        "carapace.session": "warm-1",
        "carapace.managed": "true",
        "carapace.pool": "true",
    }
    runtime._client.containers.list.return_value = [session_container, pool_container, stale_container]

    sandboxes = await runtime.list_sandboxes()

    assert sandboxes == {"sess-1": ["container-1", "container-3"], "warm-1": ["container-2"]}
    labels = runtime._client.containers.list.call_args.kwargs["filters"]["label"]
    assert labels == ["carapace.managed=true", "carapace.instance=default"]


@pytest.mark.asyncio
async def test_create_sandbox_labels_the_container_with_its_instance(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    runtime.create = AsyncMock(return_value="container-1")

    await runtime.create_sandbox(
        SandboxConfig(name="carapace-sandbox-s", sandbox_id="s", session_id="s", image="i", labels={"a": "b"})
    )

    container = runtime.create.await_args.args[0]
    assert container.labels == {"a": "b", "carapace.instance": "default"}
    assert container.network == "carapace-sandbox-default"


@pytest.mark.asyncio
async def test_docker_only_adopts_a_container_started_with_the_gate(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    runtime._network_name_cache[runtime._network_name] = runtime._network_name
    config = SandboxConfig(name="carapace-sandbox-s", sandbox_id="s", session_id="s", image="sandbox")
    await runtime.create_sandbox(config)
    original = runtime._client.containers.create.call_args.kwargs
    assert original["environment"] is None
    container = runtime._client.containers.get.return_value
    container.status = "running"
    container.attrs = {"Config": {"Cmd": original["command"]}}
    runtime.egress_probe = probe_env("10.0.0.2", 3128, "")
    assert not await runtime.is_running("container-1")

    await runtime.create_sandbox(config)
    gated = runtime._client.containers.create.call_args.kwargs
    assert gated["environment"]["PROXY_TARGET"] == "10.0.0.2/3128"
    assert gated["command"][4:] == original["command"]
    container.attrs = {"Config": {"Cmd": gated["command"]}}
    assert await runtime.is_running("container-1")


@pytest.mark.asyncio
async def test_docker_reports_the_entrypoint_failure(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    stream = MagicMock()
    stream.__iter__.return_value = iter([b"Sandbox egress self-test failed: DNS lookup of example.com succeeded\n"])
    runtime._client.containers.get.return_value.logs.return_value = stream
    with pytest.raises(SandboxStartupError, match=r"DNS lookup.*must be internal"):
        await runtime.logs("container-1", tail=None)


@pytest.mark.asyncio
async def test_get_host_ip_outside_a_container_has_no_address(tmp_path: Path, monkeypatch) -> None:
    runtime = _make_runtime(tmp_path)
    monkeypatch.setenv("HOSTNAME", "my-laptop")
    runtime._client.containers.get.side_effect = NotFound("not a container")

    assert await runtime.get_host_ip("carapace-sandbox-default") is None
    runtime._client.networks.list.assert_not_called()


@pytest.mark.asyncio
async def test_get_host_ip_in_a_container_is_its_address_on_the_network(tmp_path: Path, monkeypatch) -> None:
    runtime = _make_runtime(tmp_path)
    monkeypatch.setenv("HOSTNAME", "abc123")
    container = runtime._client.containers.get.return_value
    container.attrs = {"NetworkSettings": {"Networks": {"carapace-sandbox-default": {"IPAddress": "172.18.0.5"}}}}

    assert await runtime.get_host_ip("carapace-sandbox-default") == "172.18.0.5"


@pytest.mark.asyncio
async def test_exec_keeps_protocol_stdout_separate_from_diagnostics(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    container = runtime._client.containers.get.return_value
    container.exec_run.return_value = MagicMock(exit_code=0, output=(b"protocol\n", b"diagnostics\n"))

    result = await runtime.exec("container-1", "activate")

    assert result.stdout == "protocol\n"
    assert result.output == "protocol\n\n[stderr] diagnostics\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "out_of_memory", "died"),
    [
        ("running", True, None),
        ("exited", True, "it ran out of memory"),
        ("exited", False, "its status is exited"),
    ],
)
async def test_a_killed_exec_says_whether_the_container_died(
    tmp_path: Path, status: str, out_of_memory: bool, died: str | None
) -> None:
    runtime = _make_runtime(tmp_path)
    container = runtime._client.containers.get.return_value
    container.exec_run.return_value = MagicMock(exit_code=137, output=(b"building\n", None))
    container.status = status
    container.attrs = {"State": {"OOMKilled": out_of_memory}}

    result = await runtime.exec("container-1", "nix flake check")

    assert (result.exit_code, result.container_died) == (137, died)
    container.reload.assert_called_once_with()


@pytest.mark.asyncio
async def test_a_container_deleted_under_a_command_is_reported_not_run_again(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    container = runtime._client.containers.get.return_value
    container.exec_run.side_effect = NotFound("No such exec instance")
    in_the_command = await runtime.exec("container-1", "nix flake check")
    container.exec_run.side_effect = None
    container.exec_run.return_value = MagicMock(exit_code=137, output=(b"building\n", None))
    container.reload.side_effect = NotFound("No such container")
    after_the_command = await runtime.exec("container-1", "nix flake check")

    assert (in_the_command.exit_code, in_the_command.container_died) == (137, "it was deleted")
    assert (after_the_command.exit_code, after_the_command.container_died) == (137, "it was deleted")
    assert after_the_command.stdout == "building\n"


@pytest.mark.asyncio
async def test_list_inventory_lists_containers_and_suspended_workspaces(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    running = MagicMock()
    running.id = "container-1"
    running.status = "running"
    running.labels = {"carapace.session": "sess-1", "carapace.sandbox": "sess-1", "carapace.managed": "true"}
    running.attrs = {
        "Name": "/carapace-sandbox-sess-1",
        "Config": {"Image": "carapace-sandbox:local"},
        "Created": "2026-12-01T08:00:00.123456789Z",
    }
    runtime._client.containers.list.return_value = [running]
    for session_id in ("sess-1", "sess-2"):
        (tmp_path / "sessions" / session_id / "workspace").mkdir(parents=True)
    (tmp_path / "sessions" / "sess-without-sandbox").mkdir(parents=True)

    listings = await runtime.list_inventory()

    assert listings == [
        SandboxListing(
            sandbox_id="sess-1",
            name="carapace-sandbox-sess-1",
            container_id="container-1",
            session_id="sess-1",
            pool=False,
            status="running",
            image="carapace-sandbox:local",
            created_at=datetime(2026, 12, 1, 8, 0, 0, 123456, tzinfo=UTC),
        ),
        SandboxListing(
            sandbox_id="sess-2",
            name="sessions/sess-2/workspace",
            container_id=None,
            session_id="sess-2",
            pool=False,
            status="scaled_down",
            image=None,
            created_at=None,
        ),
    ]
    # A suspended sandbox is only its workspace, and still counts as one the session holds.
    assert retained_session_ids(listings) == {"sess-1", "sess-2"}


@pytest.mark.asyncio
async def test_destroy_sandbox_without_container_clears_workspace(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    workspace = tmp_path / "sessions" / "sess-1" / "workspace"
    workspace.mkdir(parents=True)

    await runtime.destroy_sandbox("sess-1", "carapace-sandbox-sess-1", None)

    assert not workspace.exists()
    runtime._client.containers.get.assert_not_called()

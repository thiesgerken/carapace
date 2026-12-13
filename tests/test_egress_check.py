"""A sandbox must prove its network is sealed before any session command runs."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from carapace.sandbox import egress_check
from carapace.sandbox.egress_check import SandboxStartupError, probe_env, probe_script
from carapace.sandbox.manager import SandboxManager
from carapace.sandbox.runtime import ExecResult, SandboxListing
from carapace.session.manager import SessionManager
from tests.runtime_mocks import make_runtime_mock
from tests.session_helpers import owned_session

_PROXY = "10.0.0.2/3128"


_PROXY_ANSWERS = "HTTP/1.1 407 Proxy Authentication Required"


@pytest.fixture(autouse=True)
def _single_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(egress_check, "PROBE_DEADLINE_SECONDS", 0)


def _run_probe(bin_dir: Path, proxy_host: str, proxy_port: int) -> ExecResult:
    bash = shutil.which("bash")
    assert bash is not None
    done = subprocess.run(
        [bash, "-c", probe_script()],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{Path(bash).parent}",
            **probe_env(proxy_host, proxy_port, "search svc.cluster.local\nnameserver 10.96.0.10\n"),
        },
        check=False,
    )
    return ExecResult(
        exit_code=done.returncode, output=done.stdout + done.stderr, stdout=done.stdout, stderr=done.stderr
    )


def _write_tools(bin_dir: Path, scripts: dict[str, str]) -> None:
    bin_dir.mkdir()
    for tool, script in {"sleep": "exit 0", **scripts}.items():
        stub = bin_dir / tool
        stub.write_text(f"#!/bin/sh\n{script}\n")
        stub.chmod(0o755)


def _probe(
    tmp_path: Path,
    *,
    network_open: bool,
    proxy_answer: str = _PROXY_ANSWERS,
    tools: tuple[str, ...] = ("timeout", "getent", "head"),
) -> ExecResult:
    """Run the probe script against stub tools: `timeout` decides whether a connection gets out, and
    prints what the proxy answers."""
    open_code = 0 if network_open else 1
    stubs = {
        "timeout": (
            f'case "$*" in *{_PROXY}*) printf "%s\\n" "{proxy_answer}"; exit 0;; *getent*) exit {open_code * 2};; esac'
            f"\nexit {open_code}"
        ),
        "getent": "exit 2",
        "head": "exit 0",
    }
    _write_tools(tmp_path / "bin", {tool: stubs[tool] for tool in tools})
    return _run_probe(tmp_path / "bin", "10.0.0.2", 3128)


@pytest.fixture
def listener() -> Iterator[tuple[socket.socket, list[bytes]]]:
    """A local TCP listener that sends each connection the queued reply, then closes it."""
    server = socket.create_server(("127.0.0.1", 0))
    replies: list[bytes] = []

    def serve() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                # The whole request before answering: bash's stdout is line-buffered, so the probe's printf
                # arrives in one write per line, and closing with a line unread resets the connection, which
                # can discard the reply before the probe reads it.
                request = b""
                while b"\r\n\r\n" not in request and (chunk := conn.recv(4096)):
                    request += chunk
                conn.sendall(replies[0] if replies else b"")

    threading.Thread(target=serve, daemon=True).start()
    yield server, replies
    server.close()


def test_a_sealed_sandbox_reports_nothing(tmp_path: Path) -> None:
    result = _probe(tmp_path, network_open=False)

    assert (result.exit_code, result.stdout) == (0, "")


def test_an_open_sandbox_reports_every_leak(tmp_path: Path) -> None:
    result = _probe(tmp_path, network_open=True)

    assert result.exit_code == 1
    assert result.stderr.strip().removeprefix(egress_check.FAILURE).split("; ") == [
        "direct TCP connection to 1.1.1.1:443 succeeded",
        "direct TCP connection to 8.8.8.8:53 succeeded",
        "direct TCP connection to 9.9.9.9:443 succeeded",
        "direct TCP connection to 10.96.0.10:53 succeeded",
        "DNS lookup of example.com succeeded",
    ]


def test_a_probe_that_cannot_reach_the_proxy_does_not_pass(tmp_path: Path) -> None:
    result = _probe(tmp_path, network_open=False, proxy_answer="")

    assert result.exit_code == 1
    assert "positive control failed: the session proxy at 10.0.0.2:3128 did not answer" in result.output
    assert "could not run" in result.stderr


def test_retries_until_the_policy_takes_effect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(egress_check, "PROBE_DEADLINE_SECONDS", 5)
    attempts = tmp_path / "attempts"
    _write_tools(
        tmp_path / "bin",
        {
            "timeout": f"""case "$*" in
                *{_PROXY}*) echo "{_PROXY_ANSWERS}";;
                *getent*) exit 2;;
                *1.1.1.1/443*)
                    count=0
                    if [ -f "{attempts}" ]; then read -r count < "{attempts}"; fi
                    echo "$((count + 1))" > "{attempts}"
                    [ "$count" -lt 2 ];;
                *) exit 1;;
            esac""",
            "getent": "exit 2",
            "head": "exit 0",
        },
    )
    result = _run_probe(tmp_path / "bin", "10.0.0.2", 3128)
    assert (result.exit_code, result.output) == (0, "")
    assert attempts.read_text().strip() == "3"


@pytest.mark.parametrize(
    ("reply", "answered"),
    [
        (b"HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic\r\n\r\n", True),
        # A relay that accepts the connection but cannot reach the server.
        (b"", False),
        (b"HTTP/1.1 200 OK\r\n\r\n", False),
    ],
)
def test_only_the_proxys_own_answer_passes_the_positive_control(
    tmp_path: Path, listener: tuple[socket.socket, list[bytes]], reply: bytes, answered: bool
) -> None:
    server, replies = listener
    replies.append(reply)
    real_head = shutil.which("head")
    assert real_head is not None
    # The real control: bash's /dev/tcp and head against a socket. `timeout` only drops its duration, and
    # every other connect fails, so an answered control reports nothing.
    _write_tools(
        tmp_path / "bin",
        {
            "timeout": (
                f'shift\ncase "$*" in *127.0.0.1/{server.getsockname()[1]}*) exec "$@";; '
                "*getent*) exit 2;; esac\nexit 1"
            ),
            "getent": "exit 1",
            "head": f'exec {real_head} "$@"',
        },
    )

    result = _run_probe(tmp_path / "bin", "127.0.0.1", server.getsockname()[1])

    assert (result.exit_code == 0) is answered, result.output
    assert ("positive control failed" in result.output) is not answered


def test_the_cluster_resolver_is_probed_and_loopback_resolvers_are_not() -> None:
    env = probe_env("10.0.0.2", 3128, "nameserver 127.0.0.11\nnameserver 10.96.0.10\nnameserver ::1\noptions ndots:5\n")

    assert env == {"PROXY_TARGET": "10.0.0.2/3128", "DNS_TARGETS": "10.96.0.10/53"}


def test_a_missing_tool_fails_the_probe_instead_of_passing_it(tmp_path: Path) -> None:
    result = _probe(tmp_path, network_open=False, tools=("timeout",))

    assert result.exit_code == 1
    assert "missing getent" in result.output


def _manager(tmp_path: Path, db_factory: Any, runtime: MagicMock) -> SandboxManager:
    owned_session(SessionManager(db_factory, tmp_path), "abc", "ada")
    return SandboxManager(
        runtime=runtime,
        server_host="172.18.0.1",
        network_name="carapace-sandbox-default",
        data_dir=tmp_path,
        knowledge_repo_for_session=MagicMock(),
        session_factory=db_factory,
    )


@pytest.mark.anyio
@pytest.mark.parametrize("pool", [False, True])
async def test_failed_gate_destroys_a_new_sandbox_before_use(tmp_path: Path, db_factory: Any, pool: bool) -> None:
    runtime = make_runtime_mock()
    runtime.runtime_kind = "kubernetes"
    runtime.logs.side_effect = SandboxStartupError("DNS lookup of example.com succeeded")
    lifecycle = _manager(tmp_path, db_factory, runtime)._session_lifecycle

    with pytest.raises(SandboxStartupError, match="DNS lookup"):
        if pool:
            await lifecycle.ensure_warm_sandbox("abc")
        else:
            await lifecycle.ensure_session("abc")

    runtime.destroy_sandbox.assert_awaited_once_with("abc", "carapace-sandbox-abc", "container-1")
    runtime.exec.assert_not_awaited()
    runtime.write_stdout_log.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kind", "container_id", "running"),
    [("docker", None, False), ("docker", "original", True), ("kubernetes", "original", False)],
)
async def test_failed_gate_keeps_an_existing_workspace(
    tmp_path: Path, db_factory: Any, kind: str, container_id: str | None, running: bool
) -> None:
    runtime = make_runtime_mock()
    runtime.runtime_kind = kind
    runtime.list_inventory.return_value = [
        SandboxListing(
            sandbox_id="abc",
            name="carapace-sandbox-abc",
            session_id="abc",
            container_id=container_id,
            status="running" if running else "scaled_down",
            pool=False,
            image=None,
            created_at=None,
        )
    ]
    runtime.is_running.return_value = running
    runtime.logs.side_effect = SandboxStartupError("positive control failed")
    lifecycle = _manager(tmp_path, db_factory, runtime)._session_lifecycle

    with pytest.raises(SandboxStartupError, match="positive control"):
        await lifecycle.ensure_session("abc")

    runtime.suspend_sandbox.assert_awaited_once_with("carapace-sandbox-abc", container_id or "container-1")
    runtime.destroy_sandbox.assert_not_awaited()
    runtime.exec.assert_not_awaited()


@pytest.mark.anyio
async def test_a_missing_marker_never_allows_use(tmp_path: Path, db_factory: Any) -> None:
    runtime = make_runtime_mock()
    runtime.logs.return_value = ""
    lifecycle = _manager(tmp_path, db_factory, runtime)._session_lifecycle
    lifecycle._READY_TIMEOUT_SECONDS = 0

    with pytest.raises(SandboxStartupError, match="did not become ready"):
        await lifecycle.ensure_session("abc")

    runtime.destroy_sandbox.assert_awaited_once()
    runtime.exec.assert_not_awaited()

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import socket
from datetime import datetime
from pathlib import Path
from typing import cast

import docker
import docker.models.containers
from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from docker.types import Mount as DockerMount
from docker.utils.socket import consume_socket_output, demux_adaptor, frames_iter
from loguru import logger

from .egress_check import FAILURE, INCONCLUSIVE, probe_failure, probe_script
from .runtime import (
    INSTANCE_LABEL,
    SIGKILL_EXIT_CODE,
    ContainerConfig,
    ContainerGoneError,
    ContainerRuntime,
    ExecResult,
    Mount,
    SandboxConfig,
    SandboxInspection,
    SandboxListing,
)

_FALLBACK_SOCKETS = (Path.home() / ".docker/run/docker.sock",)
# Evaluating nixpkgs for an ad-hoc `nix run` peaks around 1.3 GiB (#548).
_SANDBOX_MEMORY_LIMIT = "2g"
_CONTAINER_DELETED = "it was deleted"


def _connect() -> docker.DockerClient:
    """Connect to Docker, trying DOCKER_HOST / default socket first, then
    well-known macOS socket paths."""
    try:
        client = docker.from_env()
        client.ping()
        return client
    except DockerException:
        pass

    for sock in _FALLBACK_SOCKETS:
        if sock.exists():
            try:
                client = docker.DockerClient(base_url=f"unix://{sock}")
                client.ping()
                logger.info(f"Connected to Docker via {sock}")
                return client
            except DockerException:
                continue

    raise DockerException("Cannot connect to Docker. Is Docker Desktop running?")


class DockerRuntime(ContainerRuntime):
    runtime_kind = "docker"

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        host_data_dir: Path | None = None,
        instance: str,
        network_name: str,
    ) -> None:
        self._client = _connect()
        self._data_dir = data_dir
        self._host_data_dir = host_data_dir
        self._instance = instance
        self._network_name = network_name
        # Maps logical network name → actual Docker network name.
        # Docker Compose prefixes networks with the project name, so
        # "carapace-sandbox-default" becomes "carapace_carapace-sandbox-default".  We resolve
        # this once and reuse the actual name for all container operations.
        self._network_name_cache: dict[str, str] = {}
        logger.info("Docker runtime connected")

    def image_exists(self, tag: str) -> bool:
        """Check if a Docker image exists locally."""
        try:
            self._client.images.get(tag)
            return True
        except ImageNotFound:
            return False

    def _attached_network_for_logical(self, logical: str) -> str | None:
        """If this process runs inside a container, return the Docker network name we are
        attached to that matches *logical* (exact or ``*_{logical}`` compose prefix).

        Avoids creating a duplicate bridge when Compose uses ``project_logical`` but
        config only says ``logical``.
        """
        import os

        hostname = os.environ.get("HOSTNAME", "")
        if not hostname:
            return None

        try:
            container = self._client.containers.get(hostname)
            container.reload()
            nets: dict[str, object] = container.attrs.get("NetworkSettings", {}).get("Networks", {})
            if logical in nets:
                return logical
            suffix = f"_{logical}"
            for key in nets:
                if key.endswith(suffix):
                    return key
        except NotFound:
            pass
        return None

    def _ensure_network(self, name: str, *, internal: bool = False) -> str:
        """Ensure the network exists and return its actual Docker name.

        Docker Compose adds a project-name prefix (e.g. ``carapace_carapace-sandbox-default``).
        When the server container is already on that net, we prefer it over
        ``docker network list`` by short name (which can miss the prefixed net).
        """
        if name in self._network_name_cache:
            return self._network_name_cache[name]

        attached = self._attached_network_for_logical(name)
        lookup = attached if attached else name
        if attached and attached != name:
            logger.debug(f"Using host container's sandbox network '{attached}' (logical '{name}')")

        existing = self._client.networks.list(names=[lookup])
        if existing:
            # Pick the network whose name matches exactly or ends with _{name}.
            # n.name is str | None in the SDK stubs, so guard against None.
            actual: str = next(
                (n.name for n in existing if n.name and (n.name == lookup or n.name.endswith(f"_{lookup}"))),
                existing[0].name or lookup,
            )
            if actual != name:
                logger.debug(f"Resolved network '{name}' → '{actual}' (docker-compose prefix)")
        else:
            self._client.networks.create(lookup, driver="bridge", internal=internal)
            logger.info(f"Created Docker network '{lookup}' (internal={internal})")
            actual = lookup

        self._network_name_cache[name] = actual
        return actual

    async def ensure_network(self, name: str, *, internal: bool = False) -> None:
        """Public async wrapper — ensures the Docker network exists."""
        await asyncio.to_thread(self._ensure_network, name, internal=internal)

    async def create(self, config: ContainerConfig) -> str:
        def _create() -> str:
            actual_network = ""
            if config.network:
                actual_network = self._ensure_network(config.network, internal=True)
            self._remove_stale(config.name)

            mounts = [
                DockerMount(
                    target=m.target,
                    source=m.source,
                    type="bind",
                    read_only=m.read_only,
                )
                for m in config.mounts
            ]

            # Use the resolved (possibly prefixed) network name so the container
            # joins the correct network rather than having Docker create a new one.
            effective_config = config.model_copy(update={"network": actual_network}) if actual_network else config
            container = self._create_container(effective_config, mounts)
            container.start()

            assert container.id is not None
            logger.info(f"Created container {container.id[:12]} (image={config.image}, name={config.name})")
            return container.id

        return await asyncio.to_thread(_create)

    # ------------------------------------------------------------------
    # Sandbox lifecycle
    # ------------------------------------------------------------------

    def _host_path(self, path: Path) -> str:
        """Translate a container-local path to its host-side equivalent for bind mounts.

        When running inside Docker (DooD), the Docker daemon needs host-absolute
        paths but we only see the container-internal mount point.  If
        ``_host_data_dir`` is set we rewrite the ``_data_dir`` prefix accordingly.
        """
        resolved = path.resolve()
        if self._host_data_dir is None or self._data_dir is None:
            return str(resolved)
        try:
            rel = resolved.relative_to(self._data_dir.resolve())
        except ValueError:
            return str(resolved)
        return str(self._host_data_dir / rel)

    def _build_sandbox_mounts(self, session_id: str) -> list[Mount]:
        """Build bind-mount list for a Docker sandbox container."""
        if self._data_dir is None:
            return []
        session_workspace = self._data_dir / "sessions" / session_id / "workspace"
        return [
            Mount(
                source=self._host_path(session_workspace),
                target="/workspace",
                read_only=False,
            ),
        ]

    def _workspace_path(self, session_id: str) -> Path | None:
        if self._data_dir is None:
            return None
        return self._data_dir / "sessions" / session_id / "workspace"

    def _clear_workspace(self, session_id: str) -> None:
        workspace = self._workspace_path(session_id)
        if workspace is not None:
            shutil.rmtree(workspace, ignore_errors=True)

    def _measure_path_size(self, path: Path) -> int:
        total = 0
        for root, _, files in os.walk(path):
            root_path = Path(root)
            for name in files:
                file_path = root_path / name
                try:
                    total += file_path.lstat().st_size
                except FileNotFoundError:
                    continue
        return total

    async def create_sandbox(self, config: SandboxConfig) -> str:
        """Create a Docker container with bind mounts for the session workspace."""
        if self._data_dir is not None:
            session_workspace = self._data_dir / "sessions" / config.session_id / "workspace"
            session_workspace.mkdir(parents=True, exist_ok=True)
            session_workspace.chmod(0o777)

        mounts = self._build_sandbox_mounts(config.session_id)
        container_config = ContainerConfig(
            image=config.image,
            name=config.name,
            labels={**config.labels, INSTANCE_LABEL: self._instance},
            mounts=mounts,
            network=self._network_name,
            command=config.command,
            environment=config.environment,
        )
        return await self.create(container_config)

    async def resume_sandbox(self, name: str, image: str, command: list[str]) -> None:
        """Docker containers cannot be resumed; always raises so the caller recreates from *image*."""
        raise RuntimeError(f"Docker container {name} cannot be resumed, must be recreated")

    async def suspend_sandbox(self, name: str, container_id: str) -> None:
        """Suspend == remove in Docker (no persistent volume to keep)."""
        await self.remove(container_id)

    async def destroy_sandbox(self, session_id: str, name: str, container_id: str | None) -> None:
        """Destroy the container, if any, and its bind-mounted workspace in Docker."""
        if container_id is not None:
            await self.remove(container_id)
        await asyncio.to_thread(self._clear_workspace, session_id)

    async def sandbox_exists(self, name: str) -> str | None:
        """Return the container ID if a container with this name exists, else None."""

        def _check() -> str | None:
            try:
                container = self._client.containers.get(name)
                return container.id
            except NotFound:
                return None

        return await asyncio.to_thread(_check)

    async def list_sandboxes(self) -> dict[str, list[str]]:
        """List this instance's sandbox containers, returning ``{session_id: [container_id, ...]}``."""

        def _list() -> dict[str, list[str]]:
            containers = self._client.containers.list(
                all=True,
                filters={"label": ["carapace.managed=true", f"{INSTANCE_LABEL}={self._instance}"]},
            )
            result: dict[str, list[str]] = {}
            for c in containers:
                if "carapace.session" in c.labels:
                    result.setdefault(c.labels["carapace.session"], []).append(c.id or "")
            return result

        return await asyncio.to_thread(_list)

    def _sessions_with_workspace(self) -> set[str]:
        if self._data_dir is None:
            return set()
        sessions_dir = self._data_dir / "sessions"
        if not sessions_dir.is_dir():
            return set()
        return {entry.name for entry in sessions_dir.iterdir() if (entry / "workspace").is_dir()}

    async def list_inventory(self) -> list[SandboxListing]:
        """Containers of this instance, and suspended sandboxes, which are only their workspace."""

        def _list() -> list[SandboxListing]:
            containers = self._client.containers.list(
                all=True,
                filters={"label": ["carapace.managed=true", f"{INSTANCE_LABEL}={self._instance}"]},
            )
            listings = [
                SandboxListing(
                    sandbox_id=c.labels.get("carapace.sandbox") or c.labels["carapace.session"],
                    name=c.attrs["Name"].removeprefix("/"),
                    container_id=c.id,
                    session_id=None if c.labels.get("carapace.pool") == "true" else c.labels["carapace.session"],
                    pool=c.labels.get("carapace.pool") == "true",
                    status="running" if c.status == "running" else "stopped",
                    image=c.attrs["Config"]["Image"],
                    created_at=datetime.fromisoformat(c.attrs["Created"]),
                )
                for c in containers
                if "carapace.session" in c.labels
            ]
            with_container = {listing.session_id for listing in listings}
            suspended = sorted(self._sessions_with_workspace() - with_container)
            return listings + [
                SandboxListing(
                    sandbox_id=session_id,
                    name=f"sessions/{session_id}/workspace",
                    container_id=None,
                    session_id=session_id,
                    pool=False,
                    status="scaled_down",
                    image=None,
                    created_at=None,
                )
                for session_id in suspended
            ]

        return await asyncio.to_thread(_list)

    async def claim_warm_sandbox(self, name: str, session_id: str) -> bool:
        """Docker warm sandboxes cannot be claimed safely yet due immutable labels and bind mounts."""
        return False

    async def mark_hot_sandbox(self, name: str) -> bool:
        """Docker has no warm pool, so nothing to mark."""
        return False

    async def inspect_sandbox(
        self,
        session_id: str,
        name: str,
        container_id: str | None = None,
    ) -> SandboxInspection:
        def _inspect() -> SandboxInspection:
            workspace = self._workspace_path(session_id)
            storage_present = workspace.exists() if workspace is not None else False
            target = container_id or name
            try:
                container = self._client.containers.get(target)
                container.reload()
            except NotFound:
                return SandboxInspection(
                    exists=False,
                    status="scaled_down" if storage_present else "missing",
                    storage_present=storage_present,
                )

            status = "running" if container.status == "running" else "stopped"
            return SandboxInspection(
                exists=True,
                status=status,
                resource_id=container.id,
                resource_kind="container",
                storage_present=storage_present,
            )

        return await asyncio.to_thread(_inspect)

    async def measure_workspace_usage(self, session_id: str, container_id: str | None = None) -> int | None:
        workspace = self._workspace_path(session_id)
        if workspace is None or not workspace.exists():
            return None
        return await asyncio.to_thread(self._measure_path_size, workspace)

    def _remove_stale(self, name: str) -> None:
        try:
            stale = self._client.containers.get(name)
            stale.remove(force=True)
            logger.debug(f"Removed stale container {name}")
        except NotFound:
            pass

    def _do_create(
        self,
        config: ContainerConfig,
        mounts: list[DockerMount],
    ) -> docker.models.containers.Container:
        command = config.command or ["sh", "-c", "echo 'carapace sandbox ready' && exec sleep infinity"]
        environment = config.environment
        if self.egress_probe is not None:
            # No restart policy: this is the only start of this container. Do not publish readiness before
            # the probe passes, including when a server restart interrupts the wait.
            args = ["sh", "-c", command] if isinstance(command, str) else command
            command = ["/bin/bash", "-c", probe_script() + '\nexec "$@"', "egress-check", *args]
            environment = {**environment, **self.egress_probe}
        return self._client.containers.create(
            image=config.image,
            name=config.name,
            command=command,
            labels=config.labels,
            mounts=mounts,
            network=config.network,
            environment=environment or None,
            mem_limit=_SANDBOX_MEMORY_LIMIT,
            detach=True,
        )

    def _create_container(
        self,
        config: ContainerConfig,
        mounts: list[DockerMount],
    ) -> docker.models.containers.Container:
        try:
            return self._do_create(config, mounts)
        except ImageNotFound:
            logger.info(f"Image {config.image} not found locally, pulling…")
            self._client.images.pull(config.image)
        except APIError as exc:
            if exc.status_code != 409:
                raise
            logger.warning(f"Name conflict for {config.name}, removing and retrying")
            self._remove_stale(config.name)

        return self._do_create(config, mounts)

    async def exec(
        self,
        container_id: str,
        command: str | list[str],
        timeout: int = 30,
        env: dict[str, str] | None = None,
        workdir: str | None = None,
        stdin: bytes | None = None,
    ) -> ExecResult:
        def _exec() -> ExecResult:
            try:
                container = self._client.containers.get(container_id)
            except NotFound as err:
                raise ContainerGoneError(f"Container {container_id[:12]} no longer exists") from err
            # Absolute path: the agent can write to the directories on PATH.
            cmd = ["/bin/bash", "-c", command] if isinstance(command, str) else command

            try:
                if stdin is None:
                    result = container.exec_run(cmd, environment=env, workdir=workdir, demux=True)
                    exit_code = result.exit_code if result.exit_code is not None else -1
                    stdout_bytes, stderr_bytes = cast(tuple[bytes | None, bytes | None], result.output)
                else:
                    exit_code, stdout_bytes, stderr_bytes = self._exec_with_stdin(container, cmd, env, workdir, stdin)
            except NotFound:
                # Not a ContainerGoneError: the command had started, and the exec flow would run it again.
                deleted = ExecResult.unfinished(SIGKILL_EXIT_CODE, "Error: the container was deleted")
                return deleted.model_copy(update={"container_died": _CONTAINER_DELETED})
            except APIError as err:
                if err.status_code == 409:
                    raise ContainerGoneError(f"Container {container_id[:12]} is not running") from err
                raise

            stdout = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
            stderr = stderr_bytes.decode("utf-8", errors="replace") if stderr_bytes else ""
            result = ExecResult.from_streams(exit_code, stdout, stderr)
            if exit_code == SIGKILL_EXIT_CODE:
                return result.model_copy(update={"container_died": self._container_death(container)})
            return result

        cmd_preview = command if isinstance(command, str) else " ".join(command)
        logger.debug(f"Exec in {container_id[:12]}: {cmd_preview} (timeout={timeout}s)")

        try:
            coro = asyncio.to_thread(_exec)
            result = await (asyncio.wait_for(coro, timeout=timeout) if timeout else coro)
        except ContainerGoneError:
            raise
        except TimeoutError:
            logger.warning(f"Command timed out in {container_id[:12]} after {timeout}s: {cmd_preview}")
            return ExecResult.unfinished(-1, f"Error: command timed out ({timeout}s)")

        if result.exit_code != 0:
            logger.debug(f"Command exited {result.exit_code} in {container_id[:12]}: {cmd_preview}")
        return result

    @staticmethod
    def _container_death(container: docker.models.containers.Container) -> str | None:
        """Why *container* died after a command in it was killed; None if it still runs."""
        try:
            container.reload()
        except NotFound:
            return _CONTAINER_DELETED
        if container.status == "running":
            return None
        return "it ran out of memory" if container.attrs["State"]["OOMKilled"] else f"its status is {container.status}"

    def _exec_with_stdin(
        self,
        container: docker.models.containers.Container,
        cmd: list[str],
        env: dict[str, str] | None,
        workdir: str | None,
        stdin: bytes,
    ) -> tuple[int, bytes | None, bytes | None]:
        """Exec on the hijacked attach socket: write *stdin*, half-close it for EOF, demux the output."""
        api = self._client.api
        exec_id = api.exec_create(container.id, cmd, stdin=True, environment=env, workdir=workdir)["Id"]
        attach = api.exec_start(exec_id, socket=True)
        # Over the unix socket docker-py hands out a SocketIO; sendall/shutdown live on the socket below.
        raw = cast(socket.socket, getattr(attach, "_sock", attach))
        try:
            raw.sendall(stdin)
            raw.shutdown(socket.SHUT_WR)
            frames = (demux_adaptor(*frame) for frame in frames_iter(attach, tty=False))
            stdout_bytes, stderr_bytes = consume_socket_output(frames, demux=True)
        finally:
            raw.close()
        exit_code = api.exec_inspect(exec_id)["ExitCode"]
        return (exit_code if exit_code is not None else -1), stdout_bytes, stderr_bytes

    async def remove(self, container_id: str) -> None:
        def _remove() -> None:
            try:
                container = self._client.containers.get(container_id)
                container.remove(force=True)
                logger.info(f"Removed container {container_id[:12]}")
            except NotFound:
                logger.debug(f"Container {container_id[:12]} already gone, skip remove")

        await asyncio.to_thread(_remove)

    async def is_running(self, container_id: str) -> bool:
        def _check() -> bool:
            try:
                container = self._client.containers.get(container_id)
                # A pre-upgrade container's ready marker proves nothing. Recreate it with its workspace.
                if self.egress_probe is not None and container.attrs["Config"]["Cmd"][3:4] != ["egress-check"]:
                    return False
                return container.status == "running"
            except NotFound:
                return False

        return await asyncio.to_thread(_check)

    async def logs(self, container_id: str, tail: int | None = 40) -> str:
        def _logs() -> str:
            try:
                container = self._client.containers.get(container_id)
                if tail is not None:
                    return container.logs(tail=tail, timestamps=True).decode("utf-8", errors="replace")
                # The entrypoint prints the verdict first. Assignment messages can push it out of the tail,
                # and the sandbox can write arbitrarily much to PID 1's stdout afterwards.
                stream = container.logs(stream=True, follow=False)
                try:
                    line = next(iter(stream), b"").decode("utf-8", errors="replace").strip()
                finally:
                    stream.close()
                if line.startswith((FAILURE, INCONCLUSIVE)):
                    network = self._network_name_cache.get(self._network_name, self._network_name)
                    raise probe_failure(line, docker_network=network)
                return line
            except NotFound:
                return "(container not found)"

        return await asyncio.to_thread(_logs)

    async def get_self_network_info(self) -> dict[str, str]:
        """Return all network names → IP addresses visible to this process.

        When running inside Docker (``HOSTNAME`` resolves to a container),
        reads the container's ``NetworkSettings`` so every attached network is
        reported with its logical name.  Outside Docker falls back to
        enumerating local interfaces via the OS.
        """
        import os
        import socket

        hostname = os.environ.get("HOSTNAME", "")

        if hostname:

            def _from_docker() -> dict[str, str] | None:
                try:
                    container = self._client.containers.get(hostname)
                    container.reload()
                    nets = container.attrs.get("NetworkSettings", {}).get("Networks", {})
                    return {name: info.get("IPAddress", "") for name, info in nets.items() if info.get("IPAddress")}
                except NotFound:
                    return None

            result = await asyncio.to_thread(_from_docker)
            if result is not None:
                return result

        # Host / fallback: use SIOCGIFADDR ioctl on Linux, getaddrinfo elsewhere
        def _from_os() -> dict[str, str]:
            try:
                import fcntl
                import struct

                siocgifaddr = 0x8915
                addrs: dict[str, str] = {}
                for _, iface in socket.if_nameindex():
                    try:
                        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                            ip = socket.inet_ntoa(
                                fcntl.ioctl(s.fileno(), siocgifaddr, struct.pack("256s", iface[:15].encode()))[20:24]
                            )
                        addrs[iface] = ip
                    except OSError:
                        pass
                return addrs
            except Exception:
                # Final fallback: just resolve our own hostname
                try:
                    return {"hostname": socket.gethostbyname(socket.gethostname())}
                except Exception:
                    return {}

        return await asyncio.to_thread(_from_os)

    async def resolve_self_network_name(self, logical_name: str) -> str:
        """Return the actual Docker network name this container is attached to.

        Docker Compose prefixes network names with the project name, so the
        logical name ``carapace-sandbox-default`` becomes ``carapace_carapace-sandbox-default``.
        This method inspects the current container's ``NetworkSettings`` to find
        the real name, falling back to ``logical_name`` when not running inside
        Docker or no match is found.
        """
        import os

        hostname = os.environ.get("HOSTNAME", "")
        if not hostname:
            return logical_name

        def _resolve() -> str:
            try:
                container = self._client.containers.get(hostname)
                container.reload()
                nets: dict[str, object] = container.attrs.get("NetworkSettings", {}).get("Networks", {})
                if logical_name in nets:
                    return logical_name
                for key in nets:
                    if key.endswith(f"_{logical_name}"):
                        return key
                return logical_name
            except NotFound:
                return logical_name

        return await asyncio.to_thread(_resolve)

    async def get_host_ip(self, network: str) -> str | None:
        """This server container's IP on *network*, or ``None`` when the server does not run in a container on it.

        A server outside a container has no address that works everywhere (Docker Desktop keeps the bridge
        gateway inside its VM), so it must be given ``sandbox.server_host`` instead.
        """
        hostname = os.environ.get("HOSTNAME", "")
        if not hostname:
            return None

        def _resolve() -> str | None:
            try:
                container = self._client.containers.get(hostname)
                container.reload()
                info = container.attrs.get("NetworkSettings", {}).get("Networks", {}).get(network)
                return info.get("IPAddress") if info else None
            except NotFound:
                return None

        return await asyncio.to_thread(_resolve)

    async def write_stdout_log(self, container_id: str, message: str) -> None:
        quoted_message = shlex.quote(message)
        result = await self.exec(
            container_id,
            f"printf '%s\\n' {quoted_message} > /proc/1/fd/1",
            timeout=5,
        )
        if result.exit_code != 0:
            raise RuntimeError(f"stdout log write failed: {result.output}")

    def sandbox_hostname(self, container_id: str) -> str:
        # Sandboxes are created without an explicit hostname, so Docker uses the short container id.
        return container_id[:12]

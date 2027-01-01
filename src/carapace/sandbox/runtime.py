from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel

INSTANCE_LABEL = "carapace.instance"
# 128 + SIGKILL: what an exec ends with when its container dies, or when only the command was killed.
SIGKILL_EXIT_CODE = 137


class ContainerGoneError(Exception):
    """Raised when a container no longer exists or takes no exec because it isn't running."""


class SandboxDiedError(Exception):
    """The sandbox container died under a command, which ends the turn.

    ``str()`` is what the user reads, *agent_message* what the agent finds as the result of the cut-off call.
    """

    def __init__(self, reason: str, *, command: str, last_output: str) -> None:
        super().__init__(f"The turn stopped because the sandbox container died during a command: {reason}.")
        self.agent_message = (
            f"The sandbox container died: {reason}. That ended the turn before this call completed. "
            + "The next command gets a fresh container. Files in /workspace are kept; check what else is left, and "
            + "don't repeat the command unchanged if it caused this.\n\n"
            + f"Command that was running: {command}\n\nThe end of its output:\n{last_output}"
        )


class DuplicateSandboxError(RuntimeError):
    """Raised when more than one live sandbox claims the same session."""


class Mount(BaseModel):
    source: str
    target: str
    read_only: bool = False


class ContainerConfig(BaseModel):
    image: str
    name: str
    labels: dict[str, str] = {}
    mounts: list[Mount] = []
    network: str | None
    command: str | list[str] | None = None


class SandboxConfig(BaseModel):
    """Runtime-agnostic sandbox creation parameters.

    The manager builds this; each runtime translates it into Docker
    containers, K8s StatefulSets, etc. It has no env on purpose: the session's
    holds its token, which everyone with read access to pods could see there.
    It goes with every exec instead (``SessionContainer.session_env``).
    """

    name: str
    sandbox_id: str
    session_id: str
    image: str
    labels: dict[str, str] = {}
    command: str | list[str] | None = None


class ResourceLimits(BaseModel):
    """The configured limits of every sandbox container, in the runtime's own notation; None where none is set."""

    memory: str | None = None
    cpu: str | None = None


class ExecResult(BaseModel):
    exit_code: int
    output: str
    stdout: str
    # None when the command never finished (timeout, exec protocol error): its streams are lost and
    # ``output`` says why.
    stderr: str | None
    # Set by the exec flow, which kills processes left over from earlier calls first.
    leftover_processes_killed: int = 0
    # Sentences for the agent below the output (the exec tool's footer, which the output limit never cuts),
    # kept apart for the client.
    notes: list[str] = []
    # Why the container died under the command; None when it outlived it.
    container_died: str | None = None

    @classmethod
    def from_streams(cls, exit_code: int, stdout: str, stderr: str) -> ExecResult:
        """A finished command; ``output`` is what the agent reads: stdout, then stderr behind a marker."""
        output = f"{stdout}\n[stderr] {stderr}" if stderr else stdout
        return cls(exit_code=exit_code, output=output, stdout=stdout, stderr=stderr)

    @classmethod
    def unfinished(cls, exit_code: int, reason: str) -> ExecResult:
        """A command that never finished, so its streams are lost; *reason* is what the agent reads."""
        return cls(exit_code=exit_code, output=reason, stdout="", stderr=None)

    def leftover_note(self) -> str | None:
        """What the agent's exec tool says about processes of earlier commands it killed; None for none."""
        if not self.leftover_processes_killed:
            return None
        return f"Killed {self.leftover_processes_killed} leftover process(es) from earlier commands."

    def for_agent(self) -> ExecResult:
        """``output`` as the agent's exec tool starts from: never empty."""
        return self.model_copy(update={"output": self.output or "(no output)"})


SandboxRuntimeKind = Literal["docker", "kubernetes"]
SandboxStatus = Literal["running", "scaled_down", "stopped", "missing", "pending", "error"]


class SandboxInspection(BaseModel):
    exists: bool
    status: SandboxStatus
    resource_id: str | None = None
    resource_kind: str | None = None
    storage_present: bool = False
    provisioned_bytes: int | None = None


HOT_LABEL = "carapace.hot"


class PoolSandbox(BaseModel):
    """An unattached warm-pool sandbox and the image its pods run."""

    container_id: str
    image: str
    # Pre-assigned to a user (HOT_LABEL): only that user's session may claim it.
    hot: bool = False
    running: bool


SandboxListingStatus = Literal["running", "starting", "stopped", "scaled_down"]


class SandboxListing(BaseModel):
    """One sandbox of this instance as the runtime sees it: a warm-pool member or a session's."""

    sandbox_id: str
    # The runtime's own handle: the StatefulSet or container name, or the workspace directory of a suspended
    # Docker sandbox. A claimed pool member keeps its pool name, so it can't be derived from the session.
    name: str
    # The pod or container to exec in; None when no container is left (a suspended Docker sandbox).
    container_id: str | None
    # None for an unclaimed warm-pool member.
    session_id: str | None
    pool: bool
    # A pool member pre-assigned to a user (HOT_LABEL).
    hot: bool = False
    status: SandboxListingStatus
    # None when no container is left to tell (a suspended Docker sandbox is only its workspace).
    image: str | None
    created_at: datetime | None


def retained_session_ids(listings: Iterable[SandboxListing]) -> set[str]:
    """The sessions that hold a sandbox, running or suspended; warm-pool members hold none.

    A suspended sandbox keeps its storage, so resuming one does not count as creating a new sandbox.
    """
    return {listing.session_id for listing in listings if listing.session_id is not None}


def pool_members(listings: Iterable[SandboxListing]) -> dict[str, PoolSandbox]:
    """The unclaimed warm-pool members of a listing, keyed by sandbox id."""
    pool: dict[str, PoolSandbox] = {}
    for listing in listings:
        if not listing.pool:
            continue
        if listing.container_id is None or listing.image is None:
            raise ValueError(f"Warm-pool sandbox {listing.sandbox_id} is listed without a container")
        pool[listing.sandbox_id] = PoolSandbox(
            container_id=listing.container_id,
            image=listing.image,
            hot=listing.hot,
            running=listing.status == "running",
        )
    return pool


class ContainerRuntime(Protocol):
    runtime_kind: SandboxRuntimeKind
    # Resolved once the server knows which address the sandboxes use to reach its proxy.
    egress_probe: dict[str, str] | None = None
    # Fixed while the server runs: the agent's cached system prompt names them.
    resource_limits: ResourceLimits

    # -- Sandbox lifecycle (runtime decides Docker vs K8s details) --
    async def create_sandbox(self, config: SandboxConfig) -> str: ...
    async def resume_sandbox(self, name: str, image: str, command: list[str]) -> None:
        """Start a suspended sandbox again.

        *image* is the configured base image and *command* the sandbox's current entrypoint. Where resuming starts
        a fresh container anyway, the runtime switches the sandbox to them; a live container is never replaced.
        """
        ...

    async def suspend_sandbox(self, name: str, container_id: str) -> None: ...
    async def destroy_sandbox(self, session_id: str, name: str, container_id: str | None) -> None:
        """Remove the sandbox and its storage. *container_id* is None when no container is left."""
        ...

    async def sandbox_exists(self, name: str) -> str | None:
        """Return the container/pod ID if the sandbox resource exists, else None."""
        ...

    async def list_sandboxes(self) -> dict[str, list[str]]:
        """Return ``{session_id: [container_or_pod_id, ...]}`` for all live managed sandboxes.

        A session normally owns one sandbox. All are returned so that callers can
        detect and handle a session with several instead of seeing an arbitrary one.
        """
        ...

    async def list_inventory(self) -> list[SandboxListing]:
        """Every sandbox of this instance, pool members and scaled-down ones included; deleting ones left out.

        One listing answers everything a session start asks: the user's sandbox count, whether the session
        already has one, and which pool members are free.
        """
        ...

    async def claim_warm_sandbox(self, name: str, session_id: str) -> bool:
        """Mark a warm sandbox as claimed for *session_id* if the runtime supports it; drops HOT_LABEL."""
        ...

    async def mark_hot_sandbox(self, name: str) -> bool:
        """Label an unclaimed warm sandbox with HOT_LABEL; False when it is no unclaimed pool member."""
        ...

    async def inspect_sandbox(
        self,
        session_id: str,
        name: str,
        container_id: str | None = None,
    ) -> SandboxInspection: ...

    async def measure_workspace_usage(self, session_id: str, container_id: str | None = None) -> int | None: ...

    # -- Low-level operations --
    async def exec(
        self,
        container_id: str,
        command: str | list[str],
        timeout: int = 30,
        env: dict[str, str] | None = None,
        workdir: str | None = None,
        stdin: bytes | None = None,
    ) -> ExecResult:
        """Run *command*; *stdin*, when given, is written to its stdin, which is then closed.

        *env* holds the session's token, so it must not end up where others can read it: in a request URL, a
        command line or a log.
        """
        ...

    def sandbox_hostname(self, container_id: str) -> str:
        """The hostname a process inside the sandbox sees."""
        ...

    async def is_running(self, container_id: str) -> bool: ...
    async def resolve_self_network_name(self, logical_name: str) -> str: ...
    async def get_host_ip(self, network: str) -> str | None: ...
    def image_exists(self, tag: str) -> bool: ...
    async def ensure_network(self, name: str, *, internal: bool = False) -> None: ...
    async def get_self_network_info(self) -> dict[str, str]: ...
    async def logs(self, container_id: str, tail: int | None = 40) -> str:
        """The log tail, or with tail=None the startup output, raising on a failed egress gate."""
        ...

    async def write_stdout_log(self, container_id: str, message: str) -> None: ...

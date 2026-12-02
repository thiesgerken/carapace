from __future__ import annotations

import asyncio
import contextvars
import secrets
import shlex
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from loguru import logger
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from ..database.engine import SessionFactory
from ..database.models import SandboxTokenRow
from ..git.store import parse_author
from ..security.context import ApprovalSource, ApprovalVerdict, BoundaryEvaluation
from ..spans import span
from .egress_check import PROBE_SCRIPT, probe_env, raise_for_leaks
from .exec_scope import RunningExec
from .hot import HOT_OFF, HotKnobs, HotSandbox, PrefetchSkill, PreSessionTokens, hot_assignments
from .prefetch import PREFETCH_TIMEOUT_SECONDS, STOP_PREFETCH_COMMAND, prefetch
from .runtime import (
    EGRESS_PROBE_LABEL,
    ContainerGoneError,
    ContainerRuntime,
    DuplicateSandboxError,
    ExecResult,
    PoolSandbox,
    SandboxConfig,
    SandboxListing,
    pool_members,
)
from .state import load_sandbox_snapshot


def _log_prefetch_crash(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.opt(exception=exc).warning("Prefetch into a hot sandbox crashed")


class SessionContainer(BaseModel):
    container_id: str
    session_id: str
    sandbox_id: str | None = None
    created_at: float
    last_used: float
    session_env: dict[str, str] = {}


@dataclass
class SandboxSessionLifecycleState:
    sessions: dict[str, SessionContainer]
    token_to_session: dict[str, str]
    session_tokens: dict[str, str]
    exec_temp_domains: dict[str, set[str]]
    session_current_command: dict[str, str]
    domain_approval_cbs: dict[str, Callable[[str, RunningExec], Awaitable[BoundaryEvaluation]]]
    domain_notify_cbs: dict[
        str,
        Callable[[str, str, ApprovalSource | None, ApprovalVerdict | None, str | None], None],
    ]
    exec_locks: dict[str, asyncio.Lock]
    stashed_session_env: dict[str, dict[str, str]]
    exec_notified_domains: dict[str, set[str]]
    exec_notified_credentials: dict[str, set[str]]


@dataclass(frozen=True)
class SandboxInventory:
    """One listing of this instance's sandboxes, and the pool generation it was taken in."""

    listings: list[SandboxListing]
    pool_generation: int


class SandboxSessionLifecycle:
    _READY_MARKER = "carapace sandbox ready"
    _COMMIT_TRAILER_KEY = "carapace-session"
    _WARM_POOL_PREFIX = "pool-"
    _READY_TIMEOUT_SECONDS = 180
    # Lines the claim setup script prints for the steps it ran, for its span.
    _PULLED_LINE = "carapace claim: pulled"
    _CLONED_LINE = "carapace claim: cloned"
    _LOG_FAILED_LINE = "carapace claim: assignment log failed"

    def __init__(
        self,
        *,
        runtime: ContainerRuntime,
        state: SandboxSessionLifecycleState,
        data_dir: Path,
        session_factory: SessionFactory,
        base_image: str,
        server_host: str,
        idle_timeout: int,
        proxy_port: int,
        sandbox_port: int,
        warm_pool_size: int,
        knowledge_repo_name_for_session: Callable[[str], str],
        git_author_for_session: Callable[[str], str],
        knowledge_head_for_session: Callable[[str], Awaitable[str | None]],
        nix_config: Callable[[], Awaitable[str]] | None = None,
        hot_knobs: HotKnobs = HOT_OFF,
        hot_repos: Callable[[], list[str]] = list,
        prefetch_plan: Callable[[str], Awaitable[list[PrefetchSkill]]] | None = None,
    ) -> None:
        self._runtime = runtime
        self._state = state
        self._data_dir = data_dir
        self._session_factory = session_factory
        self._base_image = base_image
        self._server_host = server_host
        self._idle_timeout = idle_timeout
        self._proxy_port = proxy_port
        self._sandbox_port = sandbox_port
        self._warm_pool_size = warm_pool_size
        self._knowledge_repo_name_for_session = knowledge_repo_name_for_session
        self._git_author_for_session = git_author_for_session
        self._knowledge_head_for_session = knowledge_head_for_session
        # The builder's cache settings for Nix in the sandbox, once the builder has answered.
        self._nix_config = nix_config
        self._warm_claim_lock = asyncio.Lock()
        # Moves on whenever the claim lock is released, so a claim can tell whether its listing from before taking
        # the lock still shows the pool: only holders of the lock add, claim or remove pool members.
        self._pool_generation = 0
        self._warm_refill_tasks: set[asyncio.Task[int]] = set()
        self._hot_knobs = hot_knobs
        # The knowledge repos of the active users, the most recently active first.
        self._hot_repos = hot_repos
        # A repo's recently used skills with their store paths, for hot sandboxes to prefetch.
        self._prefetch_plan = prefetch_plan
        # In memory only, like the pre-session tokens: after a restart the pool pass destroys what it finds.
        self._hot: dict[str, HotSandbox] = {}
        self.pre_session_tokens = PreSessionTokens()

    def hot_sandboxes(self) -> dict[str, HotSandbox]:
        return dict(self._hot)

    def schedule_warm_pool_refill(self) -> None:
        """Replenish the warm pool in the background without blocking session start."""
        if self._runtime.runtime_kind != "kubernetes":
            return
        # A fresh context: the refill outlives the turn that triggered it and must not record spans into it.
        task = asyncio.create_task(self._refill_warm_pool(), context=contextvars.Context())
        self._warm_refill_tasks.add(task)
        task.add_done_callback(self._warm_refill_tasks.discard)

    async def _refill_warm_pool(self) -> int:
        try:
            return await self.ensure_warm_pool(self._warm_pool_size)
        except Exception:
            logger.opt(exception=True).warning("Failed to replenish warm sandbox pool")
            return 0

    def _repo_name_for_session(self, session_id: str) -> str:
        return self._knowledge_repo_name_for_session(session_id)

    def _author_for_session(self, session_id: str) -> str:
        return self._git_author_for_session(session_id)

    def _load_persisted_token(self, session_id: str) -> str | None:
        with self._session_factory() as db:
            row = db.get(SandboxTokenRow, session_id)
        if row is None:
            return None
        token = row.token.strip()
        if not token:
            logger.warning(f"Ignoring empty persisted token for session {session_id}")
            return None
        self._state.session_tokens[session_id] = token
        self._state.token_to_session[token] = session_id
        logger.debug(f"Restored token for session {session_id} from database")
        return token

    def get_or_create_token(self, session_id: str) -> str:
        """Return the proxy token for *session_id*, loading or creating as needed."""
        token = self._state.session_tokens.get(session_id)
        if token:
            return token

        token = self._load_persisted_token(session_id)
        if token is not None:
            return token

        token = secrets.token_hex(16)
        try:
            with self._session_factory.begin() as db:
                existing = db.get(SandboxTokenRow, session_id)
                if existing is not None:
                    token = existing.token
                else:
                    db.add(SandboxTokenRow(session_id=session_id, token=token))
        except IntegrityError:
            # Lost a race against a concurrent writer — reuse the token they persisted.
            with self._session_factory() as db:
                row = db.get(SandboxTokenRow, session_id)
            if row is None:
                raise
            token = row.token
        self._state.session_tokens[session_id] = token
        self._state.token_to_session[token] = session_id
        return token

    def default_sandbox_id(self, session_id: str) -> str:
        """Return the default sandbox identifier for a session."""
        return session_id

    def sandbox_id_for_session(self, session_id: str) -> str:
        """Return the sandbox identifier currently assigned to *session_id*."""
        sc = self._state.sessions.get(session_id)
        if sc is not None and sc.sandbox_id:
            return sc.sandbox_id
        snapshot = load_sandbox_snapshot(self._session_factory, session_id)
        if snapshot is not None and snapshot.sandbox_id:
            return snapshot.sandbox_id
        return self.default_sandbox_id(session_id)

    def sandbox_name_for_id(self, sandbox_id: str) -> str:
        """Derive the sandbox resource name for a sandbox identifier."""
        return f"carapace-sandbox-{sandbox_id}"

    def sandbox_name(self, session_id: str) -> str:
        """Derive the sandbox resource name for a session."""
        return self.sandbox_name_for_id(self.sandbox_id_for_session(session_id))

    def assigned_sandbox_id(self, session_id: str, sc: object | None = None) -> str:
        """Return the assigned sandbox ID, preferring live session state when available."""
        sandbox_id = getattr(sc, "sandbox_id", None)
        if isinstance(sandbox_id, str) and sandbox_id:
            return sandbox_id
        return self.sandbox_id_for_session(session_id)

    def sandbox_name_for_live_resource(self, session_id: str, container_id: str) -> str:
        """Return the actual resource name for a live sandbox entry."""
        if self._runtime.runtime_kind == "kubernetes" and container_id.endswith("-0"):
            return container_id.removesuffix("-0")
        return self.sandbox_name(session_id)

    def sandbox_id_for_live_resource(self, session_id: str, container_id: str) -> str:
        """Return the sandbox ID associated with a live sandbox entry."""
        sandbox_name = self.sandbox_name_for_live_resource(session_id, container_id)
        prefix = "carapace-sandbox-"
        if sandbox_name.startswith(prefix):
            return sandbox_name.removeprefix(prefix)
        return self.sandbox_id_for_session(session_id)

    def new_pool_sandbox_id(self) -> str:
        """Return a fresh, unique sandbox ID for a warm-pool member.

        A random id (never a recycled sequence) makes it impossible for a deleted
        sandbox's id to be reused and accidentally reattach a stale session to a
        sandbox now owned by someone else. Kept short (12 hex chars) so the derived
        StatefulSet name plus k8s's controller-revision-hash stays within the 63-byte
        label limit.
        """
        return f"{self._WARM_POOL_PREFIX}{secrets.token_hex(6)}"

    def _sandbox_command(self, *, configure_proxy: bool) -> list[str]:
        prefix = "setup-proxy.sh && " if configure_proxy else ""
        return ["sh", "-c", f"{prefix}echo '{self._READY_MARKER}' && exec sleep infinity"]

    async def build_session_proxy_env(self, session_id: str) -> dict[str, str]:
        """Resolve the proxy URL and build the session's proxy env vars."""
        proxy_token = self.get_or_create_token(session_id)
        proxy_url = f"http://{self._server_host}:{self._proxy_port}"
        logger.info(f"Proxy URL for session {session_id}: {proxy_url}")
        env = self.build_proxy_env(session_id, proxy_token, proxy_url)
        if self._nix_config is not None:
            env["NIX_CONFIG"] = await self._nix_config()
        return env

    def build_proxy_env(self, session_id: str, proxy_token: str, proxy_url: str) -> dict[str, str]:
        """Build HTTP_PROXY / NO_PROXY env vars for session containers."""
        if not proxy_url:
            return {}

        scheme, rest = proxy_url.split("://", 1)
        authed_url = f"{scheme}://{session_id}:{proxy_token}@{rest}"
        no_proxy_host = rest.rsplit(":", 1)[0]
        no_proxy = ",".join([no_proxy_host, "localhost", "127.0.0.1"])
        git_url = self._git_repo_url(session_id, proxy_token, self._repo_name_for_session(session_id))
        return {
            "HTTP_PROXY": authed_url,
            "HTTPS_PROXY": authed_url,
            "http_proxy": authed_url,
            "https_proxy": authed_url,
            "ALL_PROXY": authed_url,
            "NO_PROXY": no_proxy,
            "no_proxy": no_proxy,
            "PIP_PROXY": authed_url,
            "npm_config_proxy": authed_url,
            "npm_config_https_proxy": authed_url,
            "GIT_REPO_URL": git_url,
            "CARAPACE_API_URL": f"{scheme}://{session_id}:{proxy_token}@{no_proxy_host}:{self._sandbox_port}",
            "CARAPACE_SESSION_ID": session_id,
        }

    def _git_repo_url(self, principal: str, token: str, repo_name: str) -> str:
        """The knowledge repo on the sandbox API; sandboxes reach it directly, not through the proxy."""
        return f"http://{principal}:{token}@{self._server_host}:{self._sandbox_port}/git/{repo_name}"

    async def list_inventory(self) -> SandboxInventory:
        """List this instance's sandboxes, noting the pool generation for a claim to check the listing against."""
        generation = self._pool_generation
        return SandboxInventory(await self._runtime.list_inventory(), generation)

    @asynccontextmanager
    async def _pool_lock(self) -> AsyncIterator[None]:
        async with self._warm_claim_lock:
            try:
                yield
            finally:
                self._pool_generation += 1

    def _assignment_line(self, *, sandbox_id: str, session_id: str, event: str) -> str:
        return f"carapace sandbox assignment event={event} sandbox_id={sandbox_id} session_id={session_id}"

    async def log_assignment(
        self,
        container_id: str,
        *,
        sandbox_id: str,
        session_id: str,
        event: str,
    ) -> None:
        """Emit a sandbox-assignment line into the container stdout."""
        message = self._assignment_line(sandbox_id=sandbox_id, session_id=session_id, event=event)
        try:
            await self._runtime.write_stdout_log(container_id, message)
        except Exception:
            logger.opt(exception=True).warning(
                f"Failed to write sandbox assignment log for session {session_id} ({container_id[:12]})"
            )

    async def ensure_session(
        self, session_id: str, inventory: SandboxInventory | None = None
    ) -> tuple[SessionContainer, bool]:
        """Return ``(container, needs_runtime_setup)``.

        ``needs_runtime_setup`` is True when the sandbox runtime was newly created or
        resumed after being stopped. In those cases, runtime-only state like the global
        git identity and generated command shims is lost and must be restored. A claimed
        pool member comes back with it restored already (see ``_prepare_claimed``).

        Not serialized here: callers go through ``SandboxManager``, which holds the
        per-session startup lock around this call. *inventory* is the caller's listing for this start, if it took
        one; a start that needs one and got none lists itself.
        """
        sandbox_id = self.sandbox_id_for_session(session_id)
        sandbox_name = self.sandbox_name_for_id(sandbox_id)

        if session_id in self._state.sessions:
            sc = self._state.sessions[session_id]
            if await self._runtime.is_running(sc.container_id):
                logger.debug(f"Reusing existing container {sc.container_id[:12]} for session {session_id}")
                sc.last_used = time.time()
                return sc, False
            try:
                with span("sandbox", "resume"):
                    await self._runtime.resume_sandbox(sandbox_name, self._base_image)
                sc.last_used = time.time()
                await self.wait_for_ready(sc.container_id, session_id)
                await self.log_assignment(
                    sc.container_id,
                    sandbox_id=sc.sandbox_id or sandbox_id,
                    session_id=session_id,
                    event="resume",
                )
                logger.info(f"Resumed sandbox {sandbox_name} for session {session_id}")
                return sc, True
            except Exception:
                logger.opt(exception=True).debug(f"Resume failed for {sandbox_name}, will recreate")
            await self.log_container_tail(sc.container_id, session_id)
            self.prepare_session_recreate(session_id)
        else:
            if inventory is None:
                inventory = await self.list_inventory()
            listings = inventory.listings
            # The sandbox at our snapshot's name: its name derives from its sandbox id.
            existing_id = next((item.container_id for item in listings if item.sandbox_id == sandbox_id), None)
            if self._runtime.runtime_kind == "kubernetes":
                owned_ids = [
                    item.container_id
                    for item in listings
                    if item.session_id == session_id and item.container_id is not None
                ]
                if len(owned_ids) > 1:
                    # No safe way to pick one; attaching to either could hijack the
                    # sandbox the other code path is still using or tearing down.
                    raise DuplicateSandboxError(
                        f"Session {session_id} has more than one live sandbox: {', '.join(owned_ids)}"
                    )
                owned = owned_ids[0] if owned_ids else None
                if existing_id and owned != existing_id:
                    # The sandbox at our snapshot's name is labelled for a different
                    # session. Pool ids are random uuids, so this should never happen;
                    # never silently hijack another session's sandbox.
                    raise RuntimeError(
                        f"Sandbox {sandbox_name} exists but is owned by another session, not {session_id}"
                    )
                if not existing_id and isinstance(owned, str) and owned:
                    existing_id = owned
                    sandbox_name = self.sandbox_name_for_live_resource(session_id, owned)
                    sandbox_id = self.sandbox_id_for_live_resource(session_id, owned)
            if isinstance(existing_id, str) and existing_id:
                # A sandbox claimed from the warm pool has no env in its pod spec, so exec and the skill profile
                # sync get it from session_env only. Built before the re-attach's recreate fallback: a sandbox
                # without its env must not start, and recreating it would fail on the same cause.
                with span("sandbox", "session env"):
                    session_env = await self.build_session_proxy_env(session_id)
                try:
                    if await self._runtime.is_running(existing_id):
                        logger.info(f"Re-attached to running sandbox {sandbox_name} for session {session_id}")
                        needs_runtime_setup = False
                    else:
                        with span("sandbox", "resume"):
                            await self._runtime.resume_sandbox(sandbox_name, self._base_image)
                        await self.wait_for_ready(existing_id, session_id)
                        logger.info(f"Resumed orphaned sandbox {sandbox_name} for session {session_id}")
                        needs_runtime_setup = True
                    sc = SessionContainer(
                        container_id=existing_id,
                        session_id=session_id,
                        sandbox_id=sandbox_id,
                        created_at=time.time(),
                        last_used=time.time(),
                        session_env=session_env,
                    )
                    stashed_env = self._state.stashed_session_env.pop(session_id, None)
                    if stashed_env:
                        sc.session_env.update(stashed_env)
                    self._state.sessions[session_id] = sc
                    await self.log_assignment(
                        existing_id,
                        sandbox_id=sandbox_id,
                        session_id=session_id,
                        event="reattach" if not needs_runtime_setup else "resume",
                    )
                    return sc, needs_runtime_setup
                except Exception:
                    logger.opt(exception=True).debug(
                        f"Failed to re-attach/resume orphaned sandbox {sandbox_name}, will recreate"
                    )

        try:
            with span("sandbox", "session env"):
                env = await self.build_session_proxy_env(session_id)
            command = self._sandbox_command(configure_proxy=True)

            claimed = await self.claim_warm_sandbox(session_id, env, inventory)
            if claimed is not None:
                self.schedule_warm_pool_refill()
                return claimed, False

            sandbox_config = SandboxConfig(
                name=sandbox_name,
                sandbox_id=sandbox_id,
                session_id=session_id,
                image=self._base_image,
                labels={
                    "carapace.session": session_id,
                    "carapace.sandbox": sandbox_id,
                    "carapace.managed": "true",
                },
                environment=env,
                command=command,
            )
            with span("sandbox", "create"):
                container_id = await self._runtime.create_sandbox(sandbox_config)
            await self.wait_for_ready(container_id, session_id)
            await self.log_assignment(
                container_id,
                sandbox_id=sandbox_id,
                session_id=session_id,
                event="create",
            )
            await self.clone_knowledge_repo(container_id, session_id, env=env)
        except BaseException:
            self.cleanup_tracking(session_id)
            raise

        sc = SessionContainer(
            container_id=container_id,
            session_id=session_id,
            sandbox_id=sandbox_id,
            created_at=time.time(),
            last_used=time.time(),
        )
        stashed_env = self._state.stashed_session_env.pop(session_id, None)
        if stashed_env:
            sc.session_env.update(stashed_env)
        self._state.sessions[session_id] = sc
        logger.info(f"Created sandbox container {container_id[:12]} for session {session_id}")
        self.schedule_warm_pool_refill()
        return sc, True

    async def ensure_warm_pool(self, target_size: int) -> int:
        """Ensure *target_size* unattached warm sandboxes exist and are running."""
        if self._runtime.runtime_kind != "kubernetes":
            return 0
        if target_size <= 0:
            target_size = 0

        # Serialize against claim_warm_sandbox so pool maintenance never resumes,
        # recreates, or destroys a pool entry while a claim is mid-flight.
        async with self._pool_lock():
            wanted_hot = self._wanted_hot_repos()
            pool = pool_members(await self._runtime.list_inventory())
            for sandbox_id, member in sorted(pool.items()):
                if member.image != self._base_image:
                    await self._destroy_stale_warm_sandbox(sandbox_id, member)
                elif member.hot and sandbox_id not in self._hot:
                    # From before a restart: its pre-session token is gone, and so is whose it was.
                    await self._destroy_pool_member(sandbox_id, member.container_id)
                else:
                    await self.ensure_warm_sandbox(sandbox_id)
            await self._discard_surplus_hot(wanted_hot)

            pool = pool_members(await self._runtime.list_inventory())
            while len(pool) > target_size:
                # Plain members go first: a hot one holds a clone that is ready for its user.
                sandbox_id = max(pool, key=lambda sid: (sid not in self._hot, sid))
                await self._destroy_pool_member(sandbox_id, pool.pop(sandbox_id).container_id)

            for _ in range(target_size - len(pool)):
                await self.ensure_warm_sandbox(self.new_pool_sandbox_id())
            to_prepare = await self._assign_hot(wanted_hot)
        # Outside the lock: a clone takes seconds, and claims must not wait for it.
        for hot in to_prepare:
            await self._prepare_hot(hot)
        self._start_prefetches()
        return target_size

    async def _destroy_pool_member(self, sandbox_id: str, container_id: str | None) -> None:
        """Destroy an unclaimed pool member; a hot one loses its pre-session token first."""
        self.pre_session_tokens.revoke(sandbox_id)
        if (hot := self._hot.pop(sandbox_id, None)) is not None and hot.prefetch is not None:
            hot.prefetch.cancel()
        await self._runtime.destroy_sandbox(sandbox_id, self.sandbox_name_for_id(sandbox_id), container_id)

    def _wanted_hot_repos(self) -> list[str]:
        if self._hot_knobs.max_total <= 0:
            return []
        return hot_assignments(self._hot_repos(), self._hot_knobs)

    async def _discard_surplus_hot(self, wanted_hot: list[str]) -> None:
        """Destroy hot members no active user needs any more; their workspace holds a user's repo, so none turns
        back into a plain member. Requires the claim lock."""
        wanted = Counter(wanted_hot)
        for sandbox_id, hot in sorted(self._hot.items()):
            if wanted[hot.repo] > 0:
                wanted[hot.repo] -= 1
            else:
                logger.info(f"Discarding hot sandbox {sandbox_id} of {hot.repo}: no longer among the active users")
                await self._destroy_pool_member(sandbox_id, hot.container_id)

    async def _assign_hot(self, wanted_hot: list[str]) -> list[HotSandbox]:
        """Pre-assign plain pool members to the active users that lack hot ones. Requires the claim lock."""
        held = Counter(hot.repo for hot in self._hot.values())
        missing: list[str] = []
        for repo in wanted_hot:
            if held[repo] > 0:
                held[repo] -= 1
            else:
                missing.append(repo)
        if not missing:
            return []
        pool = pool_members(await self._runtime.list_inventory())
        plain = [sid for sid, member in sorted(pool.items()) if not member.hot and sid not in self._hot]
        assigned: list[HotSandbox] = []
        for repo, sandbox_id in zip(missing, plain, strict=False):
            if not await self._runtime.mark_hot_sandbox(self.sandbox_name_for_id(sandbox_id)):
                continue
            hot = HotSandbox(sandbox_id=sandbox_id, repo=repo, container_id=pool[sandbox_id].container_id)
            self._hot[sandbox_id] = hot
            assigned.append(hot)
        return assigned

    async def _prepare_hot(self, hot: HotSandbox) -> None:
        """Clone the user's knowledge repo with a pre-session token; a failed clone discards the member.

        Another pool pass may discard the member before or during the clone (its exec then finds no pod): the
        token is issued only while the member is tracked, and revoked once it no longer is.
        """
        async with self._pool_lock():
            if self._hot.get(hot.sandbox_id) is not hot:
                return
            token = self.pre_session_tokens.issue(hot.sandbox_id, hot.repo)
        started = time.monotonic()
        # Stays set if something unexpected escapes, so the member is discarded on the way out.
        failure: str | None = "an unexpected error"
        try:
            result = await self._runtime.exec(
                hot.container_id,
                'git clone "$GIT_REPO_URL" /workspace',
                timeout=60,
                env={"GIT_REPO_URL": self._git_repo_url(hot.sandbox_id, token, hot.repo)},
            )
            failure = None if result.exit_code == 0 else f"exit {result.exit_code}: {result.output[-2000:]}"
        except ContainerGoneError:
            failure = "the sandbox went away"
        finally:
            async with self._pool_lock():
                if self._hot.get(hot.sandbox_id) is not hot:
                    self.pre_session_tokens.revoke(hot.sandbox_id)
                elif failure is not None:
                    logger.warning(f"Clone into hot sandbox {hot.sandbox_id} of {hot.repo} failed: {failure}")
                    await self._destroy_pool_member(hot.sandbox_id, hot.container_id)
                else:
                    hot.ready = True
                    elapsed = time.monotonic() - started
                    logger.info(f"Hot sandbox {hot.sandbox_id} of {hot.repo} ready, clone took {elapsed:.1f}s")

    def _start_prefetches(self) -> None:
        """Prefetch into every ready hot member that has no prefetch running. Only hot members prefetch: a
        session's sandbox kills every process before each exec, a prefetch included."""
        if self._prefetch_plan is None or self._nix_config is None:
            return
        for hot in self._hot.values():
            if hot.ready and (hot.prefetch is None or hot.prefetch.done()):
                hot.prefetch = asyncio.create_task(self._prefetch(hot))
                hot.prefetch.add_done_callback(_log_prefetch_crash)

    async def _prefetch(self, hot: HotSandbox) -> None:
        assert self._prefetch_plan is not None and self._nix_config is not None
        plan = tuple(await self._prefetch_plan(hot.repo))
        # A claim or pool pass may have dropped the member meanwhile; a token is issued only while it is tracked.
        if plan == hot.prefetch_plan or self._hot.get(hot.sandbox_id) is not hot:
            return
        # Pre-session tokens reach only the builder cache through the proxy, which is all a substitution needs.
        token = self.pre_session_tokens.issue(hot.sandbox_id, hot.repo)
        env = {
            "NIX_CONFIG": await self._nix_config(),
            "http_proxy": f"http://{hot.sandbox_id}:{token}@{self._server_host}:{self._proxy_port}",
        }

        async def run(command: str) -> ExecResult:
            return await self._runtime.exec(hot.container_id, command, timeout=PREFETCH_TIMEOUT_SECONDS, env=env)

        # Only a complete run is remembered; one with a failed skill runs again on the next pass.
        if await prefetch(hot, list(plan), self._hot_knobs.prewarm_budget_bytes, run):
            hot.prefetch_plan = plan

    async def _stop_prefetch(self, hot: HotSandbox) -> None:
        """Stop a prefetch in flight, so the session gets the sandbox's CPU and network to itself."""
        task = hot.prefetch
        if task is None or task.done():
            return
        task.cancel()
        await asyncio.wait([task])
        # Cancelling the exec leaves `nix-store` running in the sandbox. The paths it finished stay.
        with span("sandbox", "prefetch stop"):
            await self._runtime.exec(hot.container_id, STOP_PREFETCH_COMMAND, timeout=10)

    async def _destroy_stale_warm_sandbox(self, sandbox_id: str, member: PoolSandbox) -> None:
        """Destroy a pool member running an outdated image, for the refill to recreate.

        An unclaimed member's PVC holds no user data, so replacing it loses nothing.
        """
        sandbox_name = self.sandbox_name_for_id(sandbox_id)
        logger.info(
            f"Destroying warm sandbox {sandbox_name}: image {member.image} differs from configured {self._base_image}"
        )
        await self._destroy_pool_member(sandbox_id, member.container_id)

    async def claim_warm_sandbox(
        self, session_id: str, env: dict[str, str], inventory: SandboxInventory | None = None
    ) -> SessionContainer | None:
        """Attach an existing warm sandbox to *session_id* when supported by the runtime."""
        if self._warm_pool_size <= 0 or self._runtime.runtime_kind != "kubernetes":
            return None
        with span("sandbox", "warm claim") as claim:
            claimed = await self._claim_from_pool(session_id, env, inventory)
            claim.attrs["claimed"] = claimed is not None
            claim.attrs["hot"] = claimed is not None and claimed[1]
        return claimed[0] if claimed else None

    def _claim_candidates(self, session_id: str, pool: dict[str, PoolSandbox]) -> list[str]:
        """The session user's ready hot members first, then plain members. Another user's hot member never."""
        repo = self._repo_name_for_session(session_id)
        own = [sid for sid, hot in sorted(self._hot.items()) if hot.repo == repo and hot.ready and sid in pool]
        plain = [sid for sid, member in sorted(pool.items()) if not member.hot and sid not in self._hot]
        return own + plain

    async def _claim_from_pool(
        self, session_id: str, env: dict[str, str], inventory: SandboxInventory | None
    ) -> tuple[SessionContainer, bool] | None:
        """The claimed sandbox, and whether it was the user's hot one."""
        async with self._pool_lock():
            assigned = {sc.sandbox_id for sc in self._state.sessions.values() if sc.sandbox_id}
            if inventory is None or inventory.pool_generation != self._pool_generation:
                # A pool pass or another claim held the lock since the listing, and may have changed the pool.
                with span("sandbox", "pool listing"):
                    inventory = await self.list_inventory()
            pool = pool_members(inventory.listings)
            for sandbox_id in self._claim_candidates(session_id, pool):
                member = pool[sandbox_id]
                # Stale members are left for ensure_warm_pool to replace.
                if sandbox_id in assigned or member.image != self._base_image:
                    continue

                container_id = member.container_id
                sandbox_name = self.sandbox_name_for_id(sandbox_id)
                # Claimed or not, it stops being hot: a failed claim destroys it below.
                hot = self._hot.pop(sandbox_id, None)
                try:
                    if hot is not None:
                        await self._stop_prefetch(hot)
                    if not member.running:
                        await self._runtime.resume_sandbox(sandbox_name, self._base_image)
                        await self.wait_for_ready(container_id, session_id)
                    claimed = await self._runtime.claim_warm_sandbox(sandbox_name, session_id)
                    if not claimed:
                        continue
                    sc = SessionContainer(
                        container_id=container_id,
                        session_id=session_id,
                        sandbox_id=sandbox_id,
                        created_at=time.time(),
                        last_used=time.time(),
                        session_env=dict(env),
                    )
                    stashed_env = self._state.stashed_session_env.pop(session_id, None)
                    if stashed_env:
                        sc.session_env.update(stashed_env)
                    self._state.sessions[session_id] = sc
                    await self._prepare_claimed(
                        container_id, session_id, sandbox_id, sc.session_env, hot=hot is not None
                    )
                    logger.info(f"Claimed {'hot' if hot else 'warm'} sandbox {sandbox_name} for session {session_id}")
                    return sc, hot is not None
                except BaseException:
                    self._state.sessions.pop(session_id, None)
                    self._state.stashed_session_env.pop(session_id, None)
                    try:
                        await self._runtime.destroy_sandbox(session_id, sandbox_name, container_id)
                    except Exception:
                        logger.opt(exception=True).warning(
                            f"Failed to destroy warm sandbox {sandbox_name} after failed claim for {session_id}"
                        )
                    logger.opt(exception=True).warning(
                        f"Failed to claim warm sandbox {sandbox_name} for {session_id}, falling back to cold create"
                    )
                    continue
                finally:
                    # After the origin rewrite and pull, or after the failure that destroyed the sandbox.
                    self.pre_session_tokens.revoke(sandbox_id)

        return None

    async def _prepare_claimed(
        self, container_id: str, session_id: str, sandbox_id: str, env: dict[str, str], *, hot: bool
    ) -> None:
        """Set a claimed pool member up for its session in one exec: on Kubernetes each exec is a 0.2-0.5 s round trip.

        The assignment line in the pod's log; the proxy; on a hot member, its clone switched to the session's
        credentials and pulled only when the server's head moved, else a fresh clone; the commit hook; the git
        identity.
        """
        assignment = self._assignment_line(sandbox_id=sandbox_id, session_id=session_id, event="claim")
        steps = [
            "set -e",
            # A log line is no reason to give the sandbox up; the server logs the failure instead.
            f"printf '%s\\n' {shlex.quote(assignment)} > /proc/1/fd/1 || echo '{self._LOG_FAILED_LINE}'",
            "setup-proxy.sh",
        ]
        if hot:
            steps += [
                'git -C /workspace remote set-url origin "$GIT_REPO_URL"',
                # The server owns the repo, so its head tells without a fetch whether there is anything to pull.
                'if [ "$(git -C /workspace rev-parse HEAD 2>/dev/null)" != "$KNOWLEDGE_HEAD" ]; then',
                "  git -C /workspace pull --ff-only",
                f"  echo '{self._PULLED_LINE}'",
                "fi",
            ]
        steps += [
            "if [ ! -d /workspace/.git ]; then",
            '  git clone "$GIT_REPO_URL" /workspace',
            f"  echo '{self._CLONED_LINE}'",
            "fi",
            # Subshells: `set -e` ignores a failure inside an `a && b` list unless it ends the script.
            f"({self._commit_msg_hook_command()})",
            f"({self._git_identity_command(container_id, session_id)})",
        ]
        head = await self._knowledge_head_for_session(session_id) if hot else None
        with span("sandbox", "claim setup") as setup:
            result = await self._runtime.exec(
                container_id, "\n".join(steps), timeout=90, env={**env, "KNOWLEDGE_HEAD": head or ""}
            )
            if result.exit_code != 0:
                raise RuntimeError(
                    f"Claim setup failed in sandbox for {session_id} (exit {result.exit_code}): {result.output}"
                )
            printed = result.stdout.splitlines()
            if self._LOG_FAILED_LINE in printed:
                logger.warning(f"Failed to write sandbox assignment log for session {session_id} ({container_id[:12]})")
            setup.attrs["hot"] = hot
            setup.attrs["cloned"] = self._CLONED_LINE in printed
            if hot:
                setup.attrs["pulled"] = self._PULLED_LINE in printed

    async def ensure_warm_sandbox(self, sandbox_id: str) -> str:
        """Ensure an unattached warm sandbox exists for *sandbox_id*."""
        sandbox_name = self.sandbox_name_for_id(sandbox_id)
        existing_id = await self._runtime.sandbox_exists(sandbox_name)
        if isinstance(existing_id, str) and existing_id:
            if await self._runtime.is_running(existing_id):
                return existing_id
            try:
                await self._runtime.resume_sandbox(sandbox_name, self._base_image)
                await self.wait_for_ready(existing_id, sandbox_id)
                logger.info(f"Resumed warm sandbox {sandbox_name}")
                return existing_id
            except Exception:
                logger.opt(exception=True).debug(f"Resume failed for warm sandbox {sandbox_name}, will recreate")
                await self.log_container_tail(existing_id, sandbox_id)
                # The recreated member is plain: a hot one loses its record and token with the old pod.
                await self._destroy_pool_member(sandbox_id, existing_id)

        sandbox_config = SandboxConfig(
            name=sandbox_name,
            sandbox_id=sandbox_id,
            session_id=sandbox_id,
            image=self._base_image,
            labels={
                # No carapace.session yet: a pool member has no owning session until
                # claimed. The selector keys off carapace.sandbox; carapace.session is
                # stamped on claim.
                "carapace.sandbox": sandbox_id,
                "carapace.pool": "true",
                "carapace.managed": "true",
            },
            environment={},
            command=self._sandbox_command(configure_proxy=False),
        )
        container_id = await self._runtime.create_sandbox(sandbox_config)
        await self.wait_for_ready(container_id, sandbox_id)
        logger.info(f"Created warm sandbox {sandbox_name} ({container_id[:12]})")
        return container_id

    async def verify_no_direct_egress(self, resolv_conf: Path) -> None:
        """Probe from a throwaway sandbox that nothing leaves it except through the session proxy.

        Raises ``EgressCheckError`` when the probe got out, ``EgressProbeError`` when it could not tell.
        The probe is a real sandbox, so it sits behind the same network, labels and NetworkPolicy as every
        session's. The session proxy must already listen: it is the probe's positive control.
        *resolv_conf* is the server's own resolver config (``/etc/resolv.conf``), whose resolvers the probe must
        not reach.
        """
        env = probe_env(self._server_host, self._proxy_port, resolv_conf.read_text())
        # Unique per run: Kubernetes deletes a StatefulSet asynchronously, so a name is not free again right after
        # the previous run's probe was deleted, and releases sharing a namespace must not share a probe.
        probe_id = f"egress-check-{secrets.token_hex(4)}"
        name = self.sandbox_name_for_id(probe_id)
        with span("sandbox", "egress check"):
            # A server killed during an earlier check left its probe behind.
            for leftover_id, leftover_container in (await self._runtime.list_egress_probes()).items():
                await self._runtime.destroy_sandbox(
                    leftover_id, self.sandbox_name_for_id(leftover_id), leftover_container
                )
                logger.info(f"Removed leftover egress-check sandbox {leftover_id}")
            container_id = await self._runtime.create_sandbox(
                SandboxConfig(
                    name=name,
                    sandbox_id=probe_id,
                    session_id=probe_id,
                    image=self._base_image,
                    labels={"carapace.sandbox": probe_id, "carapace.managed": "true", EGRESS_PROBE_LABEL: "true"},
                    environment={},
                    command=self._sandbox_command(configure_proxy=False),
                )
            )
            try:
                await self.wait_for_ready(container_id, probe_id)
                result = await self._runtime.exec(container_id, ["bash", "-c", PROBE_SCRIPT], timeout=60, env=env)
            finally:
                await self._runtime.destroy_sandbox(probe_id, name, container_id)
        raise_for_leaks(result)
        logger.info("Sandbox egress self-test passed: no direct connection or DNS lookup got out")

    async def log_container_tail(self, container_id: str, session_id: str) -> None:
        """Log the last lines of a dead/stopped container for troubleshooting."""
        try:
            tail = await self._runtime.logs(container_id)
            if tail and tail.strip():
                logger.info(f"Last logs from container {container_id[:12]} (session {session_id}):\n{tail}")
        except Exception:
            logger.opt(exception=True).warning(f"Could not retrieve logs from container {container_id[:12]}")

    async def wait_for_ready(self, container_id: str, session_id: str) -> None:
        """Poll container logs until the ready marker appears."""
        with span("sandbox", "wait_for_ready") as wait:
            last_output = ""
            for _ in range(self._READY_TIMEOUT_SECONDS):
                last_output = await self._runtime.logs(container_id, tail=10)
                if self._READY_MARKER in last_output:
                    wait.attrs["ready"] = True
                    return
                await asyncio.sleep(1)
            wait.attrs["ready"] = False
            logger.warning(
                f"Sandbox for {session_id} did not become ready within {self._READY_TIMEOUT_SECONDS}s "
                f"(container={container_id}); last log tail: {last_output!r}"
            )

    async def clone_knowledge_repo(
        self,
        container_id: str,
        session_id: str,
        *,
        env: dict[str, str] | None = None,
    ) -> None:
        """Clone the knowledge repo into the sandbox if not already present."""
        with span("sandbox", "knowledge clone"):
            probe = await self._runtime.exec(container_id, "test -d /workspace/.git", timeout=5)
            if probe.exit_code == 0:
                logger.debug(f"Knowledge repo already present in sandbox for {session_id}")
            else:
                result = await self._runtime.exec(
                    container_id,
                    "git clone $GIT_REPO_URL /workspace",
                    timeout=60,
                    env=env,
                )
                if result.exit_code != 0:
                    raise RuntimeError(
                        f"Git clone failed in sandbox for {session_id} (exit {result.exit_code}): {result.output}"
                    )

            # Always (re)install the hook, even when the repo survived on the PVC: it may
            # predate the current hook script.
            await self.install_commit_msg_hook(container_id, session_id)

    async def setup_git_identity(self, container_id: str, session_id: str) -> None:
        """Configure git user.name and user.email globally in the sandbox.

        Global so every repo the agent clones (not just the knowledge repo) can be
        committed to. ``~/.gitconfig`` sits on the ephemeral rootfs and is lost when
        the container restarts, so it must be reapplied whenever the runtime may be
        fresh (see ``SandboxManager._attach_or_start``).
        """
        with span("sandbox", "git identity"):
            result = await self._runtime.exec(
                container_id, self._git_identity_command(container_id, session_id), timeout=10
            )
            if result.exit_code != 0:
                raise RuntimeError(
                    f"Git identity setup failed in sandbox for {session_id} (exit {result.exit_code}): {result.output}"
                )

    def _git_identity_command(self, container_id: str, session_id: str) -> str:
        name, email = parse_author(
            self._author_for_session(session_id),
            session_id=session_id,
            hostname=self._runtime.sandbox_hostname(container_id),
        )
        return (
            f"git config --global user.name {shlex.quote(name)} && git config --global user.email {shlex.quote(email)}"
        )

    async def install_commit_msg_hook(self, container_id: str, session_id: str) -> None:
        """Install a commit-msg hook that appends a session trailer to commits."""
        with span("sandbox", "hooks"):
            await self._runtime.exec(container_id, self._commit_msg_hook_command(), timeout=10)

    def _commit_msg_hook_command(self) -> str:
        key = self._COMMIT_TRAILER_KEY
        hook = (
            "#!/bin/sh\n"
            f'if ! grep -q "^{key}:" "$1"; then\n'
            f'  echo "" >> "$1"\n'
            f'  echo "{key}: $CARAPACE_SESSION_ID" >> "$1"\n'
            "fi\n"
        )
        return (
            "mkdir -p /workspace/.git/hooks && "
            f"printf '%s' '{hook}' > /workspace/.git/hooks/commit-msg && "
            "chmod +x /workspace/.git/hooks/commit-msg"
        )

    def prepare_session_recreate(self, session_id: str) -> None:
        """Drop container reference while keeping all session state."""
        sc = self._state.sessions.pop(session_id, None)
        if sc and sc.session_env:
            self._state.stashed_session_env[session_id] = dict(sc.session_env)

    def cleanup_tracking(self, session_id: str) -> None:
        """Roll back all in-memory tracking for a session."""
        self._state.sessions.pop(session_id, None)
        self._state.stashed_session_env.pop(session_id, None)
        token = self._state.session_tokens.pop(session_id, None)
        if token:
            self._state.token_to_session.pop(token, None)
        self._state.exec_temp_domains.pop(session_id, None)
        self._state.session_current_command.pop(session_id, None)
        self._state.exec_locks.pop(session_id, None)

    async def cleanup_session(self, session_id: str) -> None:
        """Suspend the sandbox while preserving broader session state."""
        sc = self._state.sessions.pop(session_id, None)
        if sc:
            sandbox_name = self.sandbox_name_for_id(self.assigned_sandbox_id(session_id, sc))
            await self._runtime.suspend_sandbox(sandbox_name, sc.container_id)
            logger.info(f"Suspended sandbox for session {session_id}")

    async def _destroy_sandbox(self, session_id: str, sc: SessionContainer | None) -> None:
        """Destroy the session's sandbox and its storage.

        Runs even without a container: a suspended Docker sandbox exists only as its workspace.
        """
        sandbox_name = self.sandbox_name_for_id(self.assigned_sandbox_id(session_id, sc))
        container_id = sc.container_id if sc else await self._runtime.sandbox_exists(sandbox_name)
        await self._runtime.destroy_sandbox(session_id, sandbox_name, container_id)

    async def destroy_session(self, session_id: str) -> None:
        """Permanently remove the sandbox and purge all tracking state."""
        await self._destroy_sandbox(session_id, self._state.sessions.pop(session_id, None))
        logger.info(f"Destroyed sandbox for session {session_id}")

        token = self._state.session_tokens.pop(session_id, None)
        if token:
            self._state.token_to_session.pop(token, None)
        self._state.exec_temp_domains.pop(session_id, None)
        self._state.session_current_command.pop(session_id, None)
        self._state.domain_approval_cbs.pop(session_id, None)
        self._state.domain_notify_cbs.pop(session_id, None)
        self._state.exec_locks.pop(session_id, None)
        self._state.exec_notified_domains.pop(session_id, None)
        self._state.exec_notified_credentials.pop(session_id, None)

    async def reset_session(self, session_id: str) -> None:
        """Full sandbox reset: destroy and let ``ensure_session`` create a fresh one."""
        await self._destroy_sandbox(session_id, self._state.sessions.pop(session_id, None))
        logger.info(f"Reset sandbox for session {session_id}")

    async def _cleanup_many(
        self,
        session_ids: list[str],
        cleanup_fn: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        cleanup = cleanup_fn or self.cleanup_session
        for sid in session_ids:
            await cleanup(sid)

    def _idle_session_ids(self) -> list[str]:
        now = time.time()
        return [sid for sid, sc in self._state.sessions.items() if now - sc.last_used > self._idle_timeout]

    async def cleanup_idle(self, cleanup_fn: Callable[[str], Awaitable[None]] | None = None) -> None:
        """Remove containers that have been idle longer than the timeout."""
        to_remove = self._idle_session_ids()
        if to_remove:
            logger.info(f"Cleaning up {len(to_remove)} idle sandbox session(s)")
        await self._cleanup_many(to_remove, cleanup_fn)

    async def cleanup_all(self, cleanup_fn: Callable[[str], Awaitable[None]] | None = None) -> None:
        """Remove all sandbox containers while preserving restartable session state."""
        session_ids = list(self._state.sessions)
        if session_ids:
            logger.info(f"Cleaning up all {len(session_ids)} sandbox session(s)")
        await self._cleanup_many(session_ids, cleanup_fn)

    async def cleanup_orphaned_sandboxes(self, known_sessions: set[str]) -> int:
        """Destroy sandbox resources whose session no longer exists on disk."""
        live = await self._runtime.list_sandboxes()
        removed = 0
        for sid, container_ids in live.items():
            if sid in known_sessions:
                continue
            for container_id in container_ids:
                sandbox_name = self.sandbox_name_for_live_resource(sid, container_id)
                await self._runtime.destroy_sandbox(sid, sandbox_name, container_id)
                logger.info(f"Removed orphaned sandbox {sandbox_name} for deleted session {sid}")
                removed += 1
        return removed

    def set_session_env(self, session_id: str, env: dict[str, str]) -> None:
        """Merge *env* into the persistent session environment."""
        sc = self._state.sessions.get(session_id)
        if sc:
            sc.session_env.update(env)

    def get_session_env(self, session_id: str) -> dict[str, str]:
        """Return a copy of the current session environment."""
        sc = self._state.sessions.get(session_id)
        return dict(sc.session_env) if sc else {}

    def verify_session_token(self, session_id: str, token: str) -> bool:
        """Return True if *token* is valid for *session_id*."""
        if session_id not in self._state.session_tokens:
            self._load_persisted_token(session_id)
        return self._state.token_to_session.get(token) == session_id

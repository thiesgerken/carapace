"""Hot sandboxes: user selection, the pre-session token, the clone before the session, and the claim."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest
from pydantic import ValidationError

from carapace.git.store import GitStore
from carapace.knowledge import KnowledgeRepoHandle
from carapace.models.config import SandboxConfig as SandboxSettings
from carapace.models.session import SessionState
from carapace.sandbox.hot import HotKnobs, PreSessionTokens, hot_assignments
from carapace.sandbox.manager import SandboxManager
from carapace.sandbox.runtime import ContainerGoneError, ExecResult, PoolSandbox
from carapace.sandbox.state import users_by_recent_activity
from carapace.session.manager import SessionManager, SessionMeta
from tests.runtime_mocks import make_runtime_mock

_IMAGE = "carapace-sandbox:latest"
_OK = ExecResult(stderr="", stdout="", exit_code=0, output="")


def test_assignments_follow_activity_up_to_the_total() -> None:
    assert hot_assignments(["ada", "thies", "bob"], HotKnobs(max_total=3, per_user=2)) == ["ada", "ada", "thies"]
    assert hot_assignments(["ada"], HotKnobs(max_total=0, per_user=1)) == []


def test_a_pre_session_token_is_bound_to_its_sandbox_and_revocable() -> None:
    tokens = PreSessionTokens()
    token = tokens.issue("pool-aa", "thies")

    grant = tokens.lookup("pool-aa", token)
    assert grant is not None and (grant.repo, grant.sandbox_id) == ("thies", "pool-aa")
    assert tokens.lookup("pool-bb", token) is None
    assert tokens.lookup("pool-aa", "guess") is None
    tokens.revoke("pool-aa")
    assert tokens.lookup("pool-aa", token) is None


def test_hot_sandboxes_must_fit_in_the_pool() -> None:
    with pytest.raises(ValidationError, match="hot_max_total"):
        SandboxSettings(warm_pool_size=1, hot_max_total=2)


def test_users_are_ordered_by_their_most_recent_session(tmp_path: Path, db_factory: Any) -> None:
    sessions = SessionManager(db_factory, tmp_path)
    now = datetime.now(tz=UTC)
    for session_id, user, age in [("s1", "ada", 1), ("s2", "thies", 3), ("s3", "ada", 30), ("s4", "bob", 10)]:
        sessions.save_meta(session_id, SessionMeta(user=user))
        state = SessionState.now(session_id=session_id)
        sessions.save_state(state.model_copy(update={"last_active": now - timedelta(days=age)}))

    assert users_by_recent_activity(db_factory, now - timedelta(days=7)) == ["ada", "thies"]


class FakePool:
    """The runtime's view of the warm pool: members, their hot label, and every exec with its env."""

    def __init__(self, *members: str) -> None:
        self.members = {sandbox_id: PoolSandbox(container_id=f"{sandbox_id}-0", image=_IMAGE) for sandbox_id in members}
        self.execs: list[tuple[str, str, dict[str, str]]] = []
        self.fail: set[str] = set()
        # Containers whose pod is gone: their execs raise.
        self.gone: set[str] = set()
        # Runs during an exec, e.g. another pool pass discarding the member mid-clone.
        self.during_exec: Callable[[], Awaitable[None]] | None = None

    async def list_pool(self) -> dict[str, PoolSandbox]:
        return {sid: member.model_copy() for sid, member in self.members.items()}

    async def mark_hot(self, name: str) -> bool:
        sandbox_id = name.removeprefix("carapace-sandbox-")
        self.members[sandbox_id] = self.members[sandbox_id].model_copy(update={"hot": True})
        return True

    async def claim(self, name: str, _session_id: str) -> bool:
        self.members.pop(name.removeprefix("carapace-sandbox-"))
        return True

    async def destroy(self, sandbox_id: str, _name: str, _container_id: str | None) -> None:
        self.members.pop(sandbox_id, None)

    async def exec(self, container_id: str, command: Any, *_args: object, **kwargs: Any) -> ExecResult:
        self.execs.append((container_id, str(command), dict(kwargs.get("env") or {})))
        if self.during_exec is not None:
            await self.during_exec()
        if container_id in self.gone:
            raise ContainerGoneError(container_id)
        if any(marker in str(command) for marker in self.fail):
            return ExecResult(stderr="", stdout="", exit_code=1, output="fatal: remote rejected")
        return _OK


def _manager(
    tmp_path: Path, db_factory: Any, pool: FakePool, *, owner: str = "thies", repos: list[str], max_total: int = 1
) -> SandboxManager:
    runtime = make_runtime_mock()
    runtime.runtime_kind = "kubernetes"
    runtime.list_pool_sandboxes = AsyncMock(side_effect=pool.list_pool)
    runtime.mark_hot_sandbox = AsyncMock(side_effect=pool.mark_hot)
    runtime.claim_warm_sandbox = AsyncMock(side_effect=pool.claim)
    runtime.destroy_sandbox = AsyncMock(side_effect=pool.destroy)
    runtime.exec = AsyncMock(side_effect=pool.exec)
    runtime.sandbox_exists = AsyncMock(side_effect=lambda name: f"{name.removeprefix('carapace-sandbox-')}-0")
    knowledge_dir = tmp_path / owner
    knowledge_dir.mkdir(exist_ok=True)
    handle = KnowledgeRepoHandle(owner=owner, knowledge_dir=knowledge_dir, git_store=GitStore(knowledge_dir))
    mgr = SandboxManager(
        runtime=runtime,
        server_host="10.0.0.1",
        network_name="carapace-sandbox-default",
        data_dir=tmp_path,
        knowledge_repo_for_session=lambda _session_id: handle,
        session_factory=db_factory,
        warm_pool_size=len(pool.members),
        sandbox_port=8322,
        hot_knobs=HotKnobs(max_total=max_total, per_user=1),
        hot_repos=lambda: repos,
    )
    lifecycle = mgr._session_lifecycle
    lifecycle.log_assignment = AsyncMock()
    # A new member would need a pod; these tests keep the pool at its size.
    lifecycle.ensure_warm_sandbox = AsyncMock(side_effect=lambda sandbox_id: f"{sandbox_id}-0")
    return mgr


def _clone_url(pool: FakePool) -> str:
    (url,) = [env["GIT_REPO_URL"] for _cid, command, env in pool.execs if command.startswith("git clone")]
    return url


@pytest.mark.anyio
async def test_an_active_user_gets_a_hot_sandbox_with_a_clone_made_by_a_pre_session_token(
    tmp_path: Path, db_factory: Any
) -> None:
    pool = FakePool("pool-aa", "pool-bb")
    mgr = _manager(tmp_path, db_factory, pool, repos=["thies"])

    await mgr.ensure_warm_pool(2)

    (hot,) = mgr._session_lifecycle.hot_sandboxes().values()
    assert (hot.sandbox_id, hot.repo, hot.ready) == ("pool-aa", "thies", True)
    assert pool.members["pool-aa"].hot and not pool.members["pool-bb"].hot
    url = urlsplit(_clone_url(pool))
    assert (url.username, url.hostname, url.port, url.path) == ("pool-aa", "10.0.0.1", 8322, "/git/thies")
    grant = mgr.pre_session_tokens.lookup("pool-aa", url.password or "")
    assert grant is not None and grant.repo == "thies"


@pytest.mark.anyio
async def test_a_failed_clone_discards_the_member_and_its_token(tmp_path: Path, db_factory: Any) -> None:
    pool = FakePool("pool-aa")
    pool.fail.add("git clone")
    mgr = _manager(tmp_path, db_factory, pool, repos=["thies"])

    await mgr.ensure_warm_pool(1)

    assert mgr._session_lifecycle.hot_sandboxes() == {}
    assert "pool-aa" not in pool.members
    assert mgr.pre_session_tokens.lookup("pool-aa", urlsplit(_clone_url(pool)).password or "") is None


@pytest.mark.anyio
async def test_hot_members_from_before_a_restart_are_destroyed(tmp_path: Path, db_factory: Any) -> None:
    pool = FakePool("pool-aa", "pool-bb")
    pool.members["pool-aa"] = pool.members["pool-aa"].model_copy(update={"hot": True})
    mgr = _manager(tmp_path, db_factory, pool, repos=[])

    await mgr.ensure_warm_pool(2)

    assert "pool-aa" not in pool.members
    assert "pool-bb" in pool.members


@pytest.mark.anyio
async def test_a_user_who_is_no_longer_active_loses_the_hot_sandbox(tmp_path: Path, db_factory: Any) -> None:
    pool = FakePool("pool-aa")
    repos = ["thies"]
    mgr = _manager(tmp_path, db_factory, pool, repos=repos)
    await mgr.ensure_warm_pool(1)
    token = urlsplit(_clone_url(pool)).password or ""

    repos.clear()
    await mgr.ensure_warm_pool(1)

    assert mgr._session_lifecycle.hot_sandboxes() == {}
    assert "pool-aa" not in pool.members
    assert mgr.pre_session_tokens.lookup("pool-aa", token) is None


async def _claim(mgr: SandboxManager, session_id: str = "sess-1") -> tuple[Any, list[tuple[str, str, dict[str, str]]]]:
    env = {
        "GIT_REPO_URL": f"http://{session_id}:session-token@10.0.0.1:8322/git/thies",
        "CARAPACE_SESSION_ID": session_id,
    }
    return await mgr._session_lifecycle.claim_warm_sandbox(session_id, env), env


@pytest.mark.anyio
async def test_the_claim_takes_the_users_hot_sandbox_switches_it_to_the_session_and_revokes_the_token(
    tmp_path: Path, db_factory: Any
) -> None:
    pool = FakePool("pool-aa", "pool-bb")
    mgr = _manager(tmp_path, db_factory, pool, repos=["thies"])
    await mgr.ensure_warm_pool(2)
    token = urlsplit(_clone_url(pool)).password or ""
    pool.execs.clear()

    sc, env = await _claim(mgr)

    assert sc is not None and sc.sandbox_id == "pool-aa"
    commands = [command for _cid, command, _env in pool.execs]
    assert commands[0] == "setup-proxy.sh"
    adopt = next(e for e in pool.execs if "remote set-url origin" in e[1])
    assert adopt[1] == 'git -C /workspace remote set-url origin "$GIT_REPO_URL" && git -C /workspace pull --ff-only'
    assert adopt[2]["GIT_REPO_URL"] == env["GIT_REPO_URL"]
    assert not any(command.startswith("git clone") for command in commands)
    assert mgr.pre_session_tokens.lookup("pool-aa", token) is None
    assert mgr._session_lifecycle.hot_sandboxes() == {}


@pytest.mark.anyio
async def test_another_users_session_never_gets_the_hot_sandbox(tmp_path: Path, db_factory: Any) -> None:
    pool = FakePool("pool-aa")
    mgr = _manager(tmp_path, db_factory, pool, repos=["ada"])
    await mgr.ensure_warm_pool(1)
    assert pool.members["pool-aa"].hot

    sc, _env = await _claim(mgr)

    assert sc is None
    assert "pool-aa" in pool.members


@pytest.mark.anyio
async def test_a_failed_pull_falls_back_to_a_plain_member_and_still_revokes_the_token(
    tmp_path: Path, db_factory: Any
) -> None:
    pool = FakePool("pool-aa", "pool-bb")
    mgr = _manager(tmp_path, db_factory, pool, repos=["thies"])
    await mgr.ensure_warm_pool(2)
    token = urlsplit(_clone_url(pool)).password or ""
    pool.fail.add("pull --ff-only")

    sc, _env = await _claim(mgr)

    assert sc is not None and sc.sandbox_id == "pool-bb"
    assert "pool-aa" not in pool.members
    assert mgr.pre_session_tokens.lookup("pool-aa", token) is None


def _clone_urls(pool: FakePool) -> dict[str, str]:
    return {cid: env["GIT_REPO_URL"] for cid, command, env in pool.execs if command.startswith("git clone")}


@pytest.mark.anyio
async def test_a_member_whose_pod_vanished_mid_clone_does_not_strand_the_others(
    tmp_path: Path, db_factory: Any
) -> None:
    pool = FakePool("pool-aa", "pool-bb")
    pool.gone.add("pool-aa-0")
    mgr = _manager(tmp_path, db_factory, pool, repos=["thies", "ada"], max_total=2)

    await mgr.ensure_warm_pool(2)

    hot = mgr._session_lifecycle.hot_sandboxes()
    assert list(hot) == ["pool-bb"] and hot["pool-bb"].ready
    assert "pool-aa" not in pool.members
    gone_token = urlsplit(_clone_urls(pool)["pool-aa-0"]).password or ""
    assert mgr.pre_session_tokens.lookup("pool-aa", gone_token) is None


@pytest.mark.anyio
async def test_a_member_discarded_mid_clone_loses_its_token(tmp_path: Path, db_factory: Any) -> None:
    pool = FakePool("pool-aa")
    mgr = _manager(tmp_path, db_factory, pool, repos=["thies"])
    lifecycle = mgr._session_lifecycle

    async def discard() -> None:
        # Another pool pass, e.g. after the user dropped out of the selection.
        pool.during_exec = None
        async with lifecycle._warm_claim_lock:
            await lifecycle._destroy_pool_member("pool-aa", "pool-aa-0")

    pool.during_exec = discard
    await mgr.ensure_warm_pool(1)

    assert lifecycle.hot_sandboxes() == {}
    assert mgr.pre_session_tokens.lookup("pool-aa", urlsplit(_clone_url(pool)).password or "") is None


@pytest.mark.anyio
async def test_no_token_is_issued_for_a_member_discarded_before_its_clone(tmp_path: Path, db_factory: Any) -> None:
    pool = FakePool("pool-aa")
    mgr = _manager(tmp_path, db_factory, pool, repos=["thies"])
    lifecycle = mgr._session_lifecycle
    prepare = lifecycle._prepare_hot

    async def discard_first(hot: Any) -> None:
        async with lifecycle._warm_claim_lock:
            await lifecycle._destroy_pool_member(hot.sandbox_id, hot.container_id)
        await prepare(hot)

    lifecycle._prepare_hot = discard_first  # type: ignore[method-assign]
    await mgr.ensure_warm_pool(1)

    assert not any(command.startswith("git clone") for _cid, command, _env in pool.execs)
    assert mgr.pre_session_tokens._grants == {}

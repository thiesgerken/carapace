"""Hot sandboxes: user selection, the pre-session token, the clone before the session, and the claim."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest
from pydantic import ValidationError

from carapace.builder.profile import ProfilePlan
from carapace.git.store import GitStore
from carapace.knowledge import KnowledgeRepoHandle
from carapace.models.config import SandboxConfig as SandboxSettings
from carapace.models.session import SessionState
from carapace.sandbox.exec_flow import KILL_LEFTOVER_PROCESSES_COMMAND
from carapace.sandbox.hot import HotKnobs, PrefetchSkill, PreSessionTokens, hot_assignments
from carapace.sandbox.manager import SandboxManager
from carapace.sandbox.prefetch import STOP_PREFETCH_COMMAND
from carapace.sandbox.runtime import ContainerGoneError, ExecResult, SandboxListing
from carapace.sandbox.state import users_by_recent_activity
from carapace.session.manager import SessionManager
from carapace.spans import TurnTrace, attach
from tests.runtime_mocks import make_runtime_mock, sandbox_listing
from tests.session_helpers import owned_session

_IMAGE = "carapace-sandbox:latest"
_OK = ExecResult(stderr="", stdout="", exit_code=0, output="")


def test_assignments_follow_activity_up_to_the_total() -> None:
    assert hot_assignments(["ada", "thies", "bob"], HotKnobs(max_total=3, per_user=2, prewarm_budget_bytes=0)) == [
        "ada",
        "ada",
        "thies",
    ]
    assert hot_assignments(["ada"], HotKnobs(max_total=0, per_user=1, prewarm_budget_bytes=0)) == []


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
        owned_session(sessions, session_id, user)
        state = SessionState.now(origin="user", session_id=session_id)
        sessions.save_state(state.model_copy(update={"last_active": now - timedelta(days=age)}))

    assert users_by_recent_activity(db_factory, now - timedelta(days=7)) == ["ada", "thies"]


class FakePool:
    """The runtime's view of the warm pool: members, their hot label, and every exec with its env."""

    def __init__(self, *members: str) -> None:
        self.members = {
            sandbox_id: sandbox_listing(sandbox_id, f"{sandbox_id}-0", image=_IMAGE) for sandbox_id in members
        }
        self.execs: list[tuple[str, str, dict[str, str]]] = []
        self.fail: set[str] = set()
        # Commands containing one of these never finish, like a long substitution.
        self.hang: set[str] = set()
        self.dry_run_output = ""
        # Containers whose pod is gone: their execs raise.
        self.gone: set[str] = set()
        # Runs during an exec, e.g. another pool pass discarding the member mid-clone.
        self.during_exec: Callable[[], Awaitable[None]] | None = None

    async def list_inventory(self) -> list[SandboxListing]:
        return [member.model_copy() for member in self.members.values()]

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
        if any(marker in str(command) for marker in self.hang):
            await asyncio.Event().wait()
        if "--dry-run" in str(command):
            return ExecResult(stderr=self.dry_run_output, stdout="", exit_code=0, output=self.dry_run_output)
        return _OK


def _manager(
    tmp_path: Path,
    db_factory: Any,
    pool: FakePool,
    *,
    owner: str = "thies",
    repos: list[str],
    max_total: int = 1,
    prefetch_plan: Callable[[str], Awaitable[list[PrefetchSkill]]] | None = None,
) -> SandboxManager:
    runtime = make_runtime_mock()
    runtime.runtime_kind = "kubernetes"
    runtime.list_inventory = AsyncMock(side_effect=pool.list_inventory)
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
        proxy_port=3128,
        nix_config=AsyncMock(return_value="substituters = http://cache.carapace.internal"),
        hot_knobs=HotKnobs(max_total=max_total, per_user=1, prewarm_budget_bytes=1 << 30),
        hot_repos=lambda: repos,
        prefetch_plan=prefetch_plan,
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
    # One exec sets the claimed member up, with the session's credentials.
    ((_cid, setup, setup_env),) = pool.execs
    assert "event=claim sandbox_id=pool-aa session_id=sess-1" in setup
    assert 'git -C /workspace remote set-url origin "$GIT_REPO_URL"' in setup
    assert setup_env["GIT_REPO_URL"] == env["GIT_REPO_URL"]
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
async def test_a_failed_claim_setup_falls_back_to_a_plain_member_and_still_revokes_the_token(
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


_WEATHER = PrefetchSkill(skill="weather", store_paths=(f"/nix/store/{'a' * 32}-weather",))
_NOTES = PrefetchSkill(skill="notes", store_paths=(f"/nix/store/{'d' * 32}-notes",))


def _plan(*skills: PrefetchSkill) -> AsyncMock:
    return AsyncMock(return_value=list(skills))


async def _prefetched(mgr: SandboxManager) -> None:
    for hot in mgr._session_lifecycle.hot_sandboxes().values():
        if hot.prefetch is not None:
            await hot.prefetch


@pytest.mark.anyio
async def test_a_ready_hot_sandbox_prefetches_through_the_builder_cache_with_its_pre_session_token(
    tmp_path: Path, db_factory: Any
) -> None:
    pool = FakePool("pool-aa")
    pool.dry_run_output = "this path will be fetched (1.0 MiB download, 4.0 MiB unpacked):\n"
    plan = _plan(_WEATHER)
    mgr = _manager(tmp_path, db_factory, pool, repos=["thies"], prefetch_plan=plan)

    await mgr.ensure_warm_pool(1)
    await _prefetched(mgr)

    plan.assert_awaited_once_with("thies")
    fetch = [e for e in pool.execs if "nix-store -r" in e[1]]
    assert [command.split("nix-store -r ", 1)[1] for _cid, command, _env in fetch] == [
        f"--dry-run {_WEATHER.store_paths[0]}",
        f"{_WEATHER.store_paths[0]} > /dev/null",
    ]
    env = fetch[-1][2]
    # The shared settings, then one path over one connection at a time, so live sessions keep the proxy and CPU.
    assert env["NIX_CONFIG"] == (
        "substituters = http://cache.carapace.internal\nmax-substitution-jobs = 1\nhttp-connections = 1"
    )
    proxy = urlsplit(env["http_proxy"])
    assert (proxy.username, proxy.hostname, proxy.port) == ("pool-aa", "10.0.0.1", 3128)
    assert mgr.pre_session_tokens.lookup("pool-aa", proxy.password or "") is not None
    (hot,) = mgr._session_lifecycle.hot_sandboxes().values()
    assert (hot.prefetch_done, hot.prefetch_total, hot.prefetched_bytes) == (1, 1, 4 << 20)


@pytest.mark.anyio
async def test_the_prefetch_runs_again_only_when_the_users_recent_skills_change(
    tmp_path: Path, db_factory: Any
) -> None:
    pool = FakePool("pool-aa")
    plan = _plan(_WEATHER)
    mgr = _manager(tmp_path, db_factory, pool, repos=["thies"], prefetch_plan=plan)
    await mgr.ensure_warm_pool(1)
    await _prefetched(mgr)

    await mgr.ensure_warm_pool(1)
    await _prefetched(mgr)
    plan.return_value = [_NOTES, _WEATHER]
    await mgr.ensure_warm_pool(1)
    await _prefetched(mgr)

    dry_runs = [command.rsplit(" ", 1)[1] for _cid, command, _env in pool.execs if "--dry-run" in command]
    assert dry_runs == [_WEATHER.store_paths[0], _NOTES.store_paths[0], _WEATHER.store_paths[0]]


@pytest.mark.anyio
async def test_a_prefetch_with_a_failed_skill_runs_again_on_the_next_pass(tmp_path: Path, db_factory: Any) -> None:
    pool = FakePool("pool-aa")
    pool.dry_run_output = "this path will be fetched (1.0 MiB download, 4.0 MiB unpacked):\n"
    pool.fail.add("exec timeout")
    mgr = _manager(tmp_path, db_factory, pool, repos=["thies"], prefetch_plan=_plan(_WEATHER))
    await mgr.ensure_warm_pool(1)
    await _prefetched(mgr)

    pool.fail.clear()
    await mgr.ensure_warm_pool(1)
    await _prefetched(mgr)

    (hot,) = mgr._session_lifecycle.hot_sandboxes().values()
    assert sum("exec timeout" in command for _cid, command, _env in pool.execs) == 2
    assert (hot.prefetch_done, hot.prefetch_total) == (1, 1)


@pytest.mark.anyio
async def test_the_claim_stops_the_prefetch_before_the_session_gets_the_sandbox(
    tmp_path: Path, db_factory: Any
) -> None:
    pool = FakePool("pool-aa")
    pool.dry_run_output = "this path will be fetched (1.0 MiB download, 4.0 MiB unpacked):\n"
    pool.hang.add("exec timeout")
    mgr = _manager(tmp_path, db_factory, pool, repos=["thies"], prefetch_plan=_plan(_WEATHER))
    await mgr.ensure_warm_pool(1)
    (hot,) = mgr._session_lifecycle.hot_sandboxes().values()
    while not any("exec timeout" in command for _cid, command, _env in pool.execs):
        await asyncio.sleep(0)
    pool.execs.clear()

    sc, _env = await _claim(mgr)

    assert sc is not None and sc.sandbox_id == "pool-aa"
    assert hot.prefetch is not None and hot.prefetch.cancelled()
    commands = [command for _cid, command, _env in pool.execs]
    assert commands[0] == STOP_PREFETCH_COMMAND
    assert commands[1].startswith("set -e\n")
    assert not any("nix-store" in command for command in commands)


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


class _LocalPod:
    """Runs sandbox scripts with bash on this machine: /workspace maps into *root*, what goes to the pod's log lands
    in *log*, and HOME is an empty directory, as in a fresh container."""

    def __init__(self, root: Path) -> None:
        self.workspace = root / "workspace"
        self.log = root / "pod.log"
        self.home = root / "home"
        self.home.mkdir(parents=True)
        # The skill profile's bin, in the container layer like the real one.
        self.env = {
            "PATH": f"{self.home}/profile/bin:{os.environ['PATH']}",
            "HOME": str(self.home),
            "GIT_CONFIG_NOSYSTEM": "1",
        }

    async def exec(self, _container_id: str, command: str, *_args: object, **kwargs: Any) -> ExecResult:
        proc = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            command.replace("/workspace", str(self.workspace)).replace("/proc/1/fd/1", str(self.log)),
            env=self.env | (kwargs.get("env") or {}),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate()
        stdout, stderr = out.decode(), err.decode()
        return ExecResult(stdout=stdout, stderr=stderr, exit_code=proc.returncode or 0, output=stdout + stderr)

    def git(self, *args: str, cwd: Path) -> str:
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True, capture_output=True, text=True).stdout


def _commit(pod: _LocalPod, repo: Path, name: str) -> None:
    (repo / name).write_text(name)
    pod.git("add", name, cwd=repo)
    pod.git("-c", "user.name=Demo", "-c", "user.email=demo@example.com", "commit", "-qm", name, cwd=repo)


async def _claim_setup(mgr: SandboxManager, pod: _LocalPod, *, hot: bool) -> dict[str, object]:
    lifecycle = mgr._session_lifecycle
    runtime: Any = lifecycle._runtime
    runtime.exec = AsyncMock(side_effect=pod.exec)
    trace = TurnTrace("t1", on_change=lambda _span: None)
    root = trace.start("turn", "turn", parent_id=None, attrs={})
    env = {"GIT_REPO_URL": str(mgr._repo_for_session("sess-1").knowledge_dir), "CARAPACE_SESSION_ID": "sess-1"}
    with attach(trace, root.span_id):
        await lifecycle._prepare_claimed("pool-aa-0", "sess-1", "pool-aa", env, hot=hot)
    (setup,) = [s for s in trace.spans.values() if s.name == "claim setup"]
    assert setup.status == "ok"
    return setup.attrs


@pytest.mark.anyio
@pytest.mark.parametrize("server_moved", [False, True])
async def test_a_hot_claim_pulls_only_when_the_servers_head_moved(
    tmp_path: Path, db_factory: Any, server_moved: bool
) -> None:
    mgr = _manager(tmp_path, db_factory, FakePool("pool-aa"), repos=["thies"])
    server = mgr._repo_for_session("sess-1").knowledge_dir
    pod = _LocalPod(tmp_path / "pod")
    pod.git("init", "-qb", "main", cwd=server)
    _commit(pod, server, "a.md")
    pod.git("clone", "-q", str(server), str(pod.workspace), cwd=tmp_path)
    pod.git("remote", "set-url", "origin", "http://pre-session.invalid/thies", cwd=pod.workspace)
    if server_moved:
        _commit(pod, server, "b.md")

    attrs = await _claim_setup(mgr, pod, hot=True)

    assert attrs == {"hot": True, "cloned": False, "pulled": server_moved}
    head = pod.git("rev-parse", "HEAD", cwd=pod.workspace).strip()
    assert head == await mgr._repo_for_session("sess-1").git_store.head_sha()
    assert pod.git("remote", "get-url", "origin", cwd=pod.workspace).strip() == str(server)
    assert (pod.workspace / ".git" / "hooks" / "commit-msg").exists()
    assert not (pod.home / ".gitconfig").exists()


@pytest.mark.anyio
async def test_a_plain_claim_clones_in_the_same_exec(tmp_path: Path, db_factory: Any) -> None:
    mgr = _manager(tmp_path, db_factory, FakePool("pool-aa"), repos=[])
    server = mgr._repo_for_session("sess-1").knowledge_dir
    pod = _LocalPod(tmp_path / "pod")
    pod.git("init", "-qb", "main", cwd=server)
    _commit(pod, server, "a.md")

    attrs = await _claim_setup(mgr, pod, hot=False)

    assert attrs == {"hot": False, "cloned": True}
    assert (pod.workspace / "a.md").exists()
    assert (pod.workspace / ".git" / "hooks" / "commit-msg").exists()
    assert pod.log.read_text() == "carapace sandbox assignment event=claim sandbox_id=pool-aa session_id=sess-1\n"


@pytest.mark.anyio
async def test_a_claim_whose_assignment_log_fails_is_still_set_up(tmp_path: Path, db_factory: Any) -> None:
    mgr = _manager(tmp_path, db_factory, FakePool("pool-aa"), repos=[])
    server = mgr._repo_for_session("sess-1").knowledge_dir
    pod = _LocalPod(tmp_path / "pod")
    pod.git("init", "-qb", "main", cwd=server)
    _commit(pod, server, "a.md")
    pod.log.mkdir()

    attrs = await _claim_setup(mgr, pod, hot=False)

    assert attrs == {"hot": False, "cloned": True}
    assert (pod.workspace / ".git" / "hooks" / "commit-msg").exists()


@pytest.mark.anyio
async def test_a_claim_setup_whose_hook_step_fails_fails_as_a_whole(tmp_path: Path, db_factory: Any) -> None:
    mgr = _manager(tmp_path, db_factory, FakePool("pool-aa"), repos=[])
    server = mgr._repo_for_session("sess-1").knowledge_dir
    pod = _LocalPod(tmp_path / "pod")
    pod.git("init", "-qb", "main", cwd=server)
    _commit(pod, server, "a.md")
    pod.git("clone", "-q", str(server), str(pod.workspace), cwd=tmp_path)
    # A file where the hooks directory belongs: `mkdir -p` fails.
    hooks = pod.workspace / ".git" / "hooks"
    for entry in hooks.iterdir():
        entry.unlink()
    hooks.rmdir()
    hooks.write_text("")

    with pytest.raises(RuntimeError, match="Claim setup failed"):
        await _claim_setup(mgr, pod, hot=False)


@pytest.mark.anyio
async def test_a_replaced_pod_commits_finds_its_skills_and_reaches_the_proxy_without_any_setup(
    tmp_path: Path, db_factory: Any
) -> None:
    # #550: Kubernetes replaces a claimed sandbox's pod under the same name. carapace does not notice and sets
    # nothing up again; the next command still has to commit as the session, find its skill and use the proxy.
    mgr = _manager(tmp_path, db_factory, FakePool("pool-aa"), repos=[])
    owned_session(SessionManager(db_factory, tmp_path), "sess-1", "thies")
    server = mgr._repo_for_session("sess-1").knowledge_dir
    pod = _LocalPod(tmp_path / "pod")
    pod.git("init", "-qb", "main", cwd=server)
    _commit(pod, server, "a.md")
    # On the PVC from before, so the claim setup clones nothing.
    pod.git("clone", "-q", str(server), str(pod.workspace), cwd=tmp_path)
    plan = ProfilePlan(store_paths=(f"/nix/store/{'a' * 32}-weather-skill",), excluded={})

    async def plan_for(_session_id: str) -> ProfilePlan:
        return plan

    mgr.set_skill_profile_plan_callback(plan_for)
    # The skill profile lives in the container layer, like the real one under /nix.
    skill = pod.home / "profile" / "bin" / "weather"
    marker = pod.home / "profile" / "marker"
    probe = "# replaced-pod probe"

    async def exec(container_id: str, command: Any, *args: object, **kwargs: Any) -> ExecResult:
        # The leftover-process killer must not run on this machine, nor `nix-env`: both are played here.
        if command == KILL_LEFTOVER_PROCESSES_COMMAND:
            held = marker.read_text() if marker.exists() else ""
            return ExecResult(stderr="", stdout=f"0\n{held}", exit_code=0, output="")
        if isinstance(command, list) and "nix-env" in command[-1]:
            # Slower than the command, as a real install is.
            await asyncio.sleep(0.3)
            skill.parent.mkdir(parents=True, exist_ok=True)
            skill.write_text("#!/bin/sh\necho sunny\n")
            skill.chmod(0o755)
            marker.write_text(plan.digest)
            return _OK
        if isinstance(command, str) and (command.startswith("set -e\n") or probe in command):
            return await pod.exec(container_id, command, *args, **kwargs)
        return _OK

    runtime: Any = mgr._session_lifecycle._runtime
    runtime.exec = AsyncMock(side_effect=exec)
    sc = await mgr.ensure_session("sess-1")
    assert sc.container_id == "pool-aa-0"
    assert (await mgr.exec_command("sess-1", f"weather {probe}", tool_call_id=None)).stdout == "sunny\n"
    # The replacement: a fresh container layer, the PVC as it was.
    shutil.rmtree(pod.home)
    pod.home.mkdir()

    result = await mgr.exec_command(
        "sess-1",
        "weather && mkdir -p /workspace/scratch && cd /workspace/scratch && git init -q && "
        "git commit -q --allow-empty -m p && git log -1 --format='%an <%ae> / %cn <%ce>' && "
        f'echo "$HTTPS_PROXY|$GIT_HTTP_PROXY_AUTHMETHOD|$PIP_PROXY|$npm_config_https_proxy" {probe}',
        tool_call_id=None,
    )

    assert result.exit_code == 0, result.output
    weather, author, proxies = result.stdout.splitlines()
    assert weather == "sunny"
    assert author == "carapace <carapace@pool-aa-0> / carapace <carapace@pool-aa-0>"
    https_proxy, auth_method, pip_proxy, npm_proxy = proxies.split("|")
    assert https_proxy.startswith("http://sess-1:")
    assert auth_method == "basic"
    assert pip_proxy == npm_proxy == https_proxy

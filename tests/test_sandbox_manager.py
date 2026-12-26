"""SandboxManager: sandbox lifecycle, warm pool and per-exec notification bookkeeping."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from carapace.builder.client import BuilderUnavailableError
from carapace.git.store import GitStore
from carapace.knowledge import KnowledgeRepoHandle
from carapace.sandbox.kubernetes import KubernetesRuntime
from carapace.sandbox.manager import SandboxManager
from carapace.sandbox.runtime import ContainerGoneError, DuplicateSandboxError, ExecResult, SandboxListing
from carapace.sandbox.session_lifecycle import SessionContainer
from carapace.sandbox.state import load_sandbox_snapshot
from carapace.security.context import ApprovalSource
from carapace.session.manager import SessionManager
from tests.runtime_mocks import exec_ok, make_runtime_mock, sandbox_listing
from tests.session_helpers import owned_session


def _sandbox_manager(
    *,
    runtime,
    data_dir: Path,
    session_factory,
    knowledge_dir: Path | None = None,
    knowledge_repo_for_session=None,
    **kwargs,
) -> SandboxManager:
    if knowledge_repo_for_session is None:
        if knowledge_dir is None:
            raise TypeError("knowledge_dir or knowledge_repo_for_session is required in tests")
        handle = KnowledgeRepoHandle(
            owner="thies",
            knowledge_dir=knowledge_dir,
            git_store=GitStore(knowledge_dir),
        )

        def knowledge_repo_for_session(_session_id: str) -> KnowledgeRepoHandle:
            return handle

    return SandboxManager(
        runtime=runtime,
        server_host="172.18.0.1",
        network_name="carapace-sandbox-default",
        data_dir=data_dir,
        knowledge_repo_for_session=knowledge_repo_for_session,
        session_factory=session_factory,
        **kwargs,
    )


def _seed_session_row(session_factory, data_dir: Path, *session_ids: str) -> None:
    """Create minimal `sessions` rows so snapshot/token FK constraints are satisfied."""
    mgr = SessionManager(session_factory, data_dir)
    for session_id in session_ids:
        owned_session(mgr, session_id, "thies")


_BASE_IMAGE = "carapace-sandbox:latest"


def _pool_member(sandbox_id: str, container_id: str, image: str = _BASE_IMAGE) -> SandboxListing:
    return sandbox_listing(sandbox_id, container_id, image=image)


async def _drain_warm_refill(mgr: SandboxManager) -> None:
    """Await any background warm-pool refill tasks scheduled by ensure_session."""
    tasks = list(mgr._session_lifecycle._warm_refill_tasks)
    if tasks:
        await asyncio.gather(*tasks)


class TestSandboxManagerLifecycle:
    def _make_manager(self, tmp_path: Path, db_factory) -> SandboxManager:
        runtime = make_runtime_mock()
        return _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)

    @pytest.mark.anyio
    async def test_reset_session_preserves_token(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        workspace = tmp_path / "sessions" / "sess-1" / "workspace"

        async def destroy_sandbox(_session_id: str, _name: str, _container_id: str) -> None:
            if workspace.exists():
                shutil.rmtree(workspace)

        runtime.destroy_sandbox = AsyncMock(side_effect=destroy_sandbox)
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        _seed_session_row(db_factory, tmp_path, "sess-1")
        token = mgr._session_lifecycle.get_or_create_token("sess-1")
        mgr._sessions["sess-1"] = MagicMock(container_id="c1", session_env={})
        workspace.mkdir(parents=True)
        (workspace / "note.txt").write_text("hello")

        await mgr.reset_session("sess-1")

        runtime.destroy_sandbox.assert_awaited_once_with("sess-1", "carapace-sandbox-sess-1", "c1")
        assert mgr.verify_session_token("sess-1", token)
        assert not workspace.exists()

    @pytest.mark.anyio
    async def test_reset_session_clears_claimed_sandbox_id(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        _seed_session_row(db_factory, tmp_path, "sess-1")
        mgr._sessions["sess-1"] = SessionContainer(
            container_id="warm-pod-1",
            session_id="sess-1",
            sandbox_id="warm-1",
            created_at=1.0,
            last_used=1.0,
        )

        await mgr.reset_session("sess-1")

        runtime.destroy_sandbox.assert_awaited_once_with("sess-1", "carapace-sandbox-warm-1", "warm-pod-1")
        snapshot = load_sandbox_snapshot(db_factory, "sess-1")
        assert snapshot is not None
        assert snapshot.sandbox_id is None

    @pytest.mark.anyio
    async def test_cleanup_session_continues_when_snapshot_refresh_fails(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        mgr._sessions["sess-1"] = MagicMock(container_id="c1", session_env={})
        mgr.refresh_sandbox_snapshot = AsyncMock(side_effect=[RuntimeError("before"), RuntimeError("after")])

        await mgr.cleanup_session("sess-1")

        runtime.suspend_sandbox.assert_awaited_once_with("carapace-sandbox-sess-1", "c1")
        assert "sess-1" not in mgr._sessions

    @pytest.mark.anyio
    async def test_cleanup_idle_delegates_to_lifecycle(self, tmp_path: Path, db_factory):
        mgr = self._make_manager(tmp_path, db_factory)
        mgr._session_lifecycle.cleanup_idle = AsyncMock()

        await mgr.cleanup_idle()

        mgr._session_lifecycle.cleanup_idle.assert_awaited_once()
        cleanup_fn = mgr._session_lifecycle.cleanup_idle.await_args.args[0]
        assert cleanup_fn.__self__ is mgr
        assert cleanup_fn.__func__ is SandboxManager.cleanup_session

    @pytest.mark.anyio
    async def test_cleanup_all_delegates_to_lifecycle(self, tmp_path: Path, db_factory):
        mgr = self._make_manager(tmp_path, db_factory)
        mgr._session_lifecycle.cleanup_all = AsyncMock()

        await mgr.cleanup_all()

        mgr._session_lifecycle.cleanup_all.assert_awaited_once()
        cleanup_fn = mgr._session_lifecycle.cleanup_all.await_args.args[0]
        assert cleanup_fn.__self__ is mgr
        assert cleanup_fn.__func__ is SandboxManager.cleanup_session

    @pytest.mark.anyio
    async def test_ensure_session_persists_pending_snapshot_during_startup(self, tmp_path: Path, db_factory):
        mgr = self._make_manager(tmp_path, db_factory)

        async def fake_ensure(session_id: str, _inventory: object) -> SessionContainer:
            snapshot = load_sandbox_snapshot(db_factory, session_id)
            assert snapshot is not None
            assert snapshot.status == "pending"
            return SessionContainer(container_id="container-1", session_id=session_id, created_at=1.0, last_used=1.0)

        _seed_session_row(db_factory, tmp_path, "sess-1")
        mgr._session_lifecycle.ensure_session = AsyncMock(side_effect=fake_ensure)

        await mgr.ensure_session("sess-1")

        snapshot = load_sandbox_snapshot(db_factory, "sess-1")
        assert snapshot is not None
        assert snapshot.status == "running"
        assert snapshot.runtime == "docker"

    @pytest.mark.anyio
    async def test_ensure_session_clears_pending_snapshot_when_startup_fails(self, tmp_path: Path, db_factory):
        mgr = self._make_manager(tmp_path, db_factory)

        async def fake_ensure(session_id: str, _inventory: object) -> tuple[SessionContainer, bool]:
            snapshot = load_sandbox_snapshot(db_factory, session_id)
            assert snapshot is not None
            assert snapshot.status == "pending"
            raise RuntimeError("boom")

        _seed_session_row(db_factory, tmp_path, "sess-1")
        mgr._session_lifecycle.ensure_session = AsyncMock(side_effect=fake_ensure)

        with pytest.raises(RuntimeError, match="boom"):
            await mgr.ensure_session("sess-1")

        snapshot = load_sandbox_snapshot(db_factory, "sess-1")
        assert snapshot is not None
        assert snapshot.status == "missing"

    @pytest.mark.anyio
    async def test_ensure_warm_pool_creates_unattached_sandboxes(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(side_effect=[[], [], []])
        runtime.sandbox_exists = AsyncMock(return_value=None)
        runtime.create_sandbox = AsyncMock(side_effect=["pool-container-1", "pool-container-2"])
        runtime.logs = AsyncMock(return_value="carapace sandbox ready")
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)

        warmed = await mgr.ensure_warm_pool(2)

        assert warmed == 2
        assert runtime.create_sandbox.await_count == 2
        first = runtime.create_sandbox.await_args_list[0].args[0]
        second = runtime.create_sandbox.await_args_list[1].args[0]
        # Pool members get unique uuid-based ids, not a recycled sequence.
        assert first.sandbox_id.startswith("pool-")
        assert first.name == f"carapace-sandbox-{first.sandbox_id}"
        assert first.session_id == first.sandbox_id
        assert first.labels["carapace.pool"] == "true"
        assert first.labels["carapace.sandbox"] == first.sandbox_id
        # Pool members have no owning session until claimed.
        assert "carapace.session" not in first.labels
        assert "setup-proxy.sh" not in " ".join(first.command)
        assert second.sandbox_id.startswith("pool-")
        assert second.sandbox_id != first.sandbox_id

    @pytest.mark.anyio
    async def test_ensure_warm_pool_shrinks_extra_unattached_sandboxes(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(
            return_value=[_pool_member("warm-1", "warm-container-1"), _pool_member("warm-2", "warm-container-2")]
        )
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        mgr._session_lifecycle.ensure_warm_sandbox = AsyncMock(side_effect=["warm-container-1", "warm-container-2"])

        warmed = await mgr.ensure_warm_pool(1)

        assert warmed == 1
        runtime.destroy_sandbox.assert_awaited_once_with("warm-2", "carapace-sandbox-warm-2", "warm-container-2")

    @pytest.mark.anyio
    async def test_ensure_warm_pool_keeps_member_with_current_image(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(return_value=[_pool_member("warm-1", "warm-pod-1")])
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        mgr._session_lifecycle.ensure_warm_sandbox = AsyncMock(return_value="warm-pod-1")

        warmed = await mgr.ensure_warm_pool(1)

        assert warmed == 1
        mgr._session_lifecycle.ensure_warm_sandbox.assert_awaited_once_with("warm-1")
        runtime.destroy_sandbox.assert_not_awaited()

    @pytest.mark.anyio
    async def test_ensure_warm_pool_replaces_member_with_stale_image(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(
            side_effect=[[_pool_member("warm-1", "warm-pod-1", image="carapace-sandbox:old")], [], []]
        )
        runtime.create_sandbox = AsyncMock(return_value="pool-container-1")
        runtime.logs = AsyncMock(return_value="carapace sandbox ready")
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)

        warmed = await mgr.ensure_warm_pool(1)

        assert warmed == 1
        runtime.destroy_sandbox.assert_awaited_once_with("warm-1", "carapace-sandbox-warm-1", "warm-pod-1")
        replacement = runtime.create_sandbox.await_args.args[0]
        assert replacement.image == _BASE_IMAGE
        assert replacement.labels["carapace.pool"] == "true"

    @pytest.mark.anyio
    async def test_claim_warm_sandbox_skips_member_with_stale_image(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(
            return_value=[
                _pool_member("warm-1", "warm-pod-1", image="carapace-sandbox:old"),
                _pool_member("warm-2", "warm-pod-2"),
            ]
        )
        runtime.claim_warm_sandbox = AsyncMock(return_value=True)
        mgr = _sandbox_manager(
            runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, warm_pool_size=1, session_factory=db_factory
        )
        lifecycle = mgr._session_lifecycle
        lifecycle.log_assignment = AsyncMock()
        lifecycle._prepare_claimed = AsyncMock()

        sc = await lifecycle.claim_warm_sandbox("sess-1", {})

        assert sc is not None
        assert sc.sandbox_id == "warm-2"
        runtime.claim_warm_sandbox.assert_awaited_once_with("carapace-sandbox-warm-2", "sess-1")
        runtime.destroy_sandbox.assert_not_awaited()

    @pytest.mark.anyio
    async def test_ensure_session_claims_k8s_warm_sandbox(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(return_value=[_pool_member("warm-1", "warm-pod-1")])
        runtime.claim_warm_sandbox = AsyncMock(return_value=True)
        runtime.logs = AsyncMock(return_value="carapace sandbox ready")
        runtime.exec = AsyncMock(return_value=ExecResult(stderr="", stdout="", exit_code=0, output=""))
        mgr = _sandbox_manager(
            runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, warm_pool_size=1, session_factory=db_factory
        )
        _seed_session_row(db_factory, tmp_path, "sess-1")
        mgr._session_lifecycle.ensure_warm_pool = AsyncMock(return_value=1)

        sc = await mgr.ensure_session("sess-1")
        await _drain_warm_refill(mgr)

        assert sc.sandbox_id == "warm-1"
        assert sc.container_id == "warm-pod-1"
        runtime.create_sandbox.assert_not_awaited()
        runtime.claim_warm_sandbox.assert_awaited_once_with("carapace-sandbox-warm-1", "sess-1")
        # One listing answers the limit, the orphan check and the pool; the claim asks the API nothing else.
        runtime.list_inventory.assert_awaited_once()
        runtime.sandbox_exists.assert_not_awaited()
        runtime.is_running.assert_not_awaited()
        # Assignment log, clone and hook in one exec; proxy and git identity go with every exec instead.
        runtime.write_stdout_log.assert_not_awaited()
        (setup,) = runtime.exec.await_args_list
        assert "event=claim sandbox_id=warm-1 session_id=sess-1" in setup.args[1].splitlines()[1]
        assert 'git clone "$GIT_REPO_URL" /workspace' in setup.args[1]
        assert "git config" not in setup.args[1]
        assert sc.session_env["GIT_AUTHOR_NAME"] == "carapace"
        assert sc.session_env["GIT_COMMITTER_EMAIL"] == "carapace@warm-pod-1"
        assert sc.session_env["GIT_HTTP_PROXY_AUTHMETHOD"] == "basic"
        assert setup.kwargs["env"]["CARAPACE_SESSION_ID"] == "sess-1"
        assert setup.kwargs["env"]["GIT_REPO_URL"].endswith(f"/git/{tmp_path.name}")

        snapshot = load_sandbox_snapshot(db_factory, "sess-1")
        assert snapshot is not None
        assert snapshot.sandbox_id == "warm-1"

    @pytest.mark.anyio
    @pytest.mark.parametrize("pool_changed", [False, True])
    async def test_a_claim_lists_the_pool_again_only_when_the_pool_lock_was_taken_since_the_listing(
        self, tmp_path: Path, db_factory, pool_changed: bool
    ):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(
            side_effect=[[_pool_member("warm-1", "warm-pod-1")], [_pool_member("warm-2", "warm-pod-2")]]
        )
        runtime.claim_warm_sandbox = AsyncMock(return_value=True)
        mgr = _sandbox_manager(
            runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, warm_pool_size=1, session_factory=db_factory
        )
        lifecycle = mgr._session_lifecycle
        lifecycle._prepare_claimed = AsyncMock()
        inventory = await lifecycle.list_inventory()
        if pool_changed:
            # E.g. a pool pass that replaced warm-1 while this start waited for the lock.
            async with lifecycle._pool_lock():
                pass

        sc = await lifecycle.claim_warm_sandbox("sess-1", {}, inventory)

        assert sc is not None
        assert sc.sandbox_id == ("warm-2" if pool_changed else "warm-1")
        assert runtime.list_inventory.await_count == (2 if pool_changed else 1)

    @pytest.mark.anyio
    async def test_a_claim_resumes_a_member_the_listing_shows_not_running(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(return_value=[sandbox_listing("warm-1", "warm-pod-1", running=False)])
        runtime.claim_warm_sandbox = AsyncMock(return_value=True)
        mgr = _sandbox_manager(
            runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, warm_pool_size=1, session_factory=db_factory
        )
        lifecycle = mgr._session_lifecycle
        lifecycle.wait_for_ready = AsyncMock()
        lifecycle._prepare_claimed = AsyncMock()

        sc = await lifecycle.claim_warm_sandbox("sess-1", {})

        assert sc is not None
        runtime.resume_sandbox.assert_awaited_once_with(
            "carapace-sandbox-warm-1", _BASE_IMAGE, ["sh", "-c", "echo 'carapace sandbox ready' && exec sleep infinity"]
        )
        lifecycle.wait_for_ready.assert_awaited_once_with("warm-pod-1", "sess-1")
        runtime.is_running.assert_not_awaited()

    @pytest.mark.anyio
    async def test_ensure_session_falls_back_to_cold_create_after_failed_warm_claim(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(return_value=[_pool_member("warm-1", "warm-pod-1")])
        runtime.claim_warm_sandbox = AsyncMock(return_value=True)
        runtime.create_sandbox = AsyncMock(return_value="cold-pod-1")
        runtime.logs = AsyncMock(return_value="carapace sandbox ready")
        runtime.exec = AsyncMock(
            side_effect=[
                # The warm claim's setup, which fails on the clone.
                ExecResult(stderr="", stdout="clone failed", exit_code=1, output="clone failed"),
                # The cold create: no repo yet, clone, hook.
                ExecResult(stderr="", stdout="", exit_code=1, output=""),
                ExecResult(stderr="", stdout="", exit_code=0, output=""),
                ExecResult(stderr="", stdout="", exit_code=0, output=""),
            ]
        )
        mgr = _sandbox_manager(
            runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, warm_pool_size=1, session_factory=db_factory
        )
        _seed_session_row(db_factory, tmp_path, "sess-1")

        sc = await mgr.ensure_session("sess-1")
        await _drain_warm_refill(mgr)

        assert sc.sandbox_id == "sess-1"
        assert sc.container_id == "cold-pod-1"
        runtime.destroy_sandbox.assert_awaited_once_with("sess-1", "carapace-sandbox-warm-1", "warm-pod-1")
        # First create is the cold-create fallback; the background refill adds a pool member.
        cold_config = runtime.create_sandbox.await_args_list[0].args[0]
        assert cold_config.session_id == "sess-1"
        assert "carapace.pool" not in cold_config.labels
        refill_config = runtime.create_sandbox.await_args_list[1].args[0]
        assert refill_config.labels.get("carapace.pool") == "true"

    @pytest.mark.anyio
    async def test_concurrent_warm_claims_do_not_share_same_sandbox(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(return_value=[_pool_member("warm-1", "warm-pod-1")])
        runtime.claim_warm_sandbox = AsyncMock(return_value=True)
        runtime.create_sandbox = AsyncMock(return_value="cold-pod-2")
        mgr = _sandbox_manager(
            runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, warm_pool_size=1, session_factory=db_factory
        )
        mgr._session_lifecycle.wait_for_ready = AsyncMock()
        mgr._session_lifecycle.log_assignment = AsyncMock()
        mgr._session_lifecycle._prepare_claimed = AsyncMock()
        mgr._session_lifecycle.clone_knowledge_repo = AsyncMock()
        mgr._session_lifecycle.ensure_warm_pool = AsyncMock(return_value=1)
        _seed_session_row(db_factory, tmp_path, "sess-1", "sess-2")

        first, second = await asyncio.gather(
            mgr.ensure_session("sess-1"),
            mgr.ensure_session("sess-2"),
        )
        await _drain_warm_refill(mgr)

        assert first.sandbox_id == "warm-1"
        assert second.sandbox_id == "sess-2"
        runtime.claim_warm_sandbox.assert_awaited_once_with("carapace-sandbox-warm-1", "sess-1")
        runtime.create_sandbox.assert_awaited_once()

    @pytest.mark.anyio
    async def test_ensure_session_replenishes_warm_pool_after_claim(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        mgr = _sandbox_manager(
            runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, warm_pool_size=1, session_factory=db_factory
        )
        claimed = SessionContainer(
            container_id="warm-pod-1",
            session_id="sess-1",
            sandbox_id="warm-1",
            created_at=1.0,
            last_used=1.0,
        )
        mgr._session_lifecycle.claim_warm_sandbox = AsyncMock(return_value=claimed)
        mgr._session_lifecycle.ensure_warm_pool = AsyncMock(return_value=1)
        _seed_session_row(db_factory, tmp_path, "sess-1")

        sc = await mgr.ensure_session("sess-1")
        await _drain_warm_refill(mgr)

        assert sc is claimed
        mgr._session_lifecycle.ensure_warm_pool.assert_awaited_once_with(1)

    @pytest.mark.anyio
    async def test_ensure_session_reattaches_claimed_warm_sandbox_after_restart(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(
            return_value=[sandbox_listing("warm-1", "carapace-sandbox-warm-1-0", session_id="sess-1")]
        )
        runtime.is_running = AsyncMock(return_value=True)
        mgr = _sandbox_manager(
            runtime=runtime,
            data_dir=tmp_path,
            knowledge_dir=tmp_path,
            warm_pool_size=1,
            session_factory=db_factory,
            nix_config=AsyncMock(return_value="substituters = http://cache.carapace.internal"),
        )
        _seed_session_row(db_factory, tmp_path, "sess-1")

        sc = await mgr.ensure_session("sess-1")

        assert sc.container_id == "carapace-sandbox-warm-1-0"
        assert sc.sandbox_id == "warm-1"
        runtime.claim_warm_sandbox.assert_not_awaited()
        runtime.create_sandbox.assert_not_awaited()
        assert sc.session_env["NIX_CONFIG"] == "substituters = http://cache.carapace.internal"
        assert sc.session_env["HTTP_PROXY"].startswith("http://sess-1:")

    @pytest.mark.anyio
    async def test_reattach_fails_when_the_session_env_cannot_be_built(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(
            return_value=[sandbox_listing("warm-1", "carapace-sandbox-warm-1-0", session_id="sess-1")]
        )
        mgr = _sandbox_manager(
            runtime=runtime,
            data_dir=tmp_path,
            knowledge_dir=tmp_path,
            warm_pool_size=1,
            session_factory=db_factory,
            nix_config=AsyncMock(side_effect=BuilderUnavailableError("builder unreachable")),
        )
        _seed_session_row(db_factory, tmp_path, "sess-1")

        with pytest.raises(BuilderUnavailableError):
            await mgr.ensure_session("sess-1")

        runtime.create_sandbox.assert_not_awaited()
        runtime.destroy_sandbox.assert_not_awaited()

    @pytest.mark.anyio
    async def test_concurrent_ensure_session_for_one_session_claims_once(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(return_value=[_pool_member("warm-1", "warm-pod-1")])
        runtime.claim_warm_sandbox = AsyncMock(return_value=True)
        mgr = _sandbox_manager(
            runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, warm_pool_size=1, session_factory=db_factory
        )
        mgr._session_lifecycle.wait_for_ready = AsyncMock()
        mgr._session_lifecycle.log_assignment = AsyncMock()
        mgr._session_lifecycle.ensure_warm_pool = AsyncMock(return_value=1)
        clone_started = asyncio.Event()
        release_clone = asyncio.Event()

        async def slow_clone(*_args, **_kwargs) -> None:
            clone_started.set()
            await release_clone.wait()

        mgr._session_lifecycle._prepare_claimed = AsyncMock(side_effect=slow_clone)
        _seed_session_row(db_factory, tmp_path, "sess-1")

        first = asyncio.create_task(mgr.ensure_session("sess-1"))
        await clone_started.wait()
        second = asyncio.create_task(mgr.ensure_session("sess-1"))
        for _ in range(5):
            await asyncio.sleep(0)
        second_waited_for_first = not second.done()
        release_clone.set()
        first_sc, second_sc = await asyncio.gather(first, second)
        await _drain_warm_refill(mgr)

        # The claimed sandbox is already in _sessions while it clones; the second
        # caller must wait for the clone and skill setup instead of using it.
        assert second_waited_for_first
        assert first_sc is second_sc
        runtime.claim_warm_sandbox.assert_awaited_once_with("carapace-sandbox-warm-1", "sess-1")
        runtime.create_sandbox.assert_not_awaited()

    @pytest.mark.anyio
    async def test_refresh_git_identities_only_touches_owner_sandboxes(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        mgr._repo_for_session("sess-thies").git_store.author_template = "Thies <thies@%h>"
        sessions = SessionManager(db_factory, tmp_path)
        for session_id, user in [("sess-thies", "thies"), ("sess-ben", "ben")]:
            owned_session(sessions, session_id, user)
            mgr._sessions[session_id] = SessionContainer(
                container_id=f"container-{user}", session_id=session_id, created_at=1.0, last_used=1.0
            )

        mgr.refresh_git_identities("thies")

        assert mgr._sessions["sess-thies"].session_env["GIT_AUTHOR_EMAIL"] == "thies@container-thies"
        assert mgr._sessions["sess-ben"].session_env == {}
        runtime.exec.assert_not_awaited()

    @pytest.mark.anyio
    async def test_a_recreated_sandbox_commits_as_its_new_container(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.create_sandbox = AsyncMock(side_effect=["container-old", "container-new"])
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        _seed_session_row(db_factory, tmp_path, "sess-1")
        await mgr.ensure_session("sess-1")

        sc = await mgr.recreate_session("sess-1")

        assert sc.container_id == "container-new"
        # Docker's %h is the container id.
        assert sc.session_env["GIT_AUTHOR_EMAIL"] == "carapace@container-new"
        assert sc.session_env["GIT_COMMITTER_EMAIL"] == "carapace@container-new"

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        "then",
        ["nothing", "container gone", "resumed", "resume failed", "suspended and resumed", "server restarted"],
    )
    async def test_a_cold_started_sandbox_gets_its_whole_env_with_each_exec_and_none_in_its_spec(
        self, tmp_path: Path, db_factory, then: str
    ):
        """*then* is what happens to the sandbox between its cold start and the command."""
        pod = "carapace-sandbox-sess-1-0"
        commands: list[dict[str, str]] = []
        refusals = 0

        async def exec(container_id: str, command: str | list[str], *args: object, **kwargs: Any) -> ExecResult:
            nonlocal refusals
            if command == "probe":
                if refusals:
                    refusals -= 1
                    raise ContainerGoneError("no container")
                commands.append(kwargs["env"])
            return await exec_ok(container_id, command, *args, **kwargs)

        def make_manager() -> SandboxManager:
            return _sandbox_manager(
                runtime=runtime,
                data_dir=tmp_path,
                knowledge_dir=tmp_path,
                session_factory=db_factory,
                nix_config=AsyncMock(return_value="substituters = http://cache\nconnect-timeout = 5"),
            )

        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.create_sandbox = AsyncMock(return_value=pod)
        runtime.exec = AsyncMock(side_effect=exec)
        mgr = make_manager()
        _seed_session_row(db_factory, tmp_path, "sess-1")

        await mgr.ensure_session("sess-1")

        runtime.list_inventory.return_value = [sandbox_listing("sess-1", pod, session_id="sess-1")]
        match then:
            case "nothing":
                # The same for the server as a pod Kubernetes replaced under its name, which goes unnoticed (#550).
                pass
            case "container gone":
                refusals = 1
            case "resumed":
                runtime.is_running.side_effect = [False, False, True, True]
            case "resume failed":
                # The StatefulSet is gone, so carapace creates a new one.
                runtime.is_running.side_effect = [False, False]
                runtime.resume_sandbox.side_effect = RuntimeError("no StatefulSet")
            case "suspended and resumed":
                await mgr.cleanup_session("sess-1")
                runtime.is_running.side_effect = [False, True]
            case "server restarted":
                mgr = make_manager()

        await mgr.exec_command("sess-1", "probe", tool_call_id=None)

        token = mgr._get_or_create_token("sess-1")
        assert commands == [
            {
                **mgr._session_lifecycle.build_proxy_env("sess-1", token, "http://172.18.0.1:3128"),
                "NIX_CONFIG": "substituters = http://cache\nconnect-timeout = 5",
                "GIT_AUTHOR_NAME": "carapace",
                "GIT_AUTHOR_EMAIL": f"carapace@{pod}",
                "GIT_COMMITTER_NAME": "carapace",
                "GIT_COMMITTER_EMAIL": f"carapace@{pod}",
            }
        ]
        assert token in commands[0]["HTTP_PROXY"]
        assert runtime.resume_sandbox.await_count == ("resume" in then)
        # The config is all either runtime learns about the sandbox.
        configs = [call.args[0] for call in runtime.create_sandbox.await_args_list]
        assert len(configs) == (2 if then == "resume failed" else 1)
        kubernetes = KubernetesRuntime(server_service="carapace", instance="default")
        for config in configs:
            assert token not in config.model_dump_json()
            statefulset = kubernetes._build_statefulset_dict(config)
            assert token not in json.dumps(statefulset)
            assert "env" not in statefulset["spec"]["template"]["spec"]["containers"][0]

    @pytest.mark.anyio
    async def test_ensure_warm_pool_is_noop_for_docker_runtime(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        mgr = _sandbox_manager(
            runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, warm_pool_size=2, session_factory=db_factory
        )

        warmed = await mgr.ensure_warm_pool(2)

        assert warmed == 0
        runtime.list_inventory.assert_not_awaited()
        runtime.create_sandbox.assert_not_awaited()

    @pytest.mark.anyio
    async def test_duplicate_sandboxes_only_block_their_own_session(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(
            return_value=[
                sandbox_listing("sess-a", "carapace-sandbox-sess-a-0", session_id="sess-a"),
                sandbox_listing("pool-1", "carapace-sandbox-pool-1-0", session_id="sess-a"),
                sandbox_listing("sess-b", "carapace-sandbox-sess-b-0", session_id="sess-b"),
            ]
        )
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        _seed_session_row(db_factory, tmp_path, "sess-a", "sess-b")

        with pytest.raises(DuplicateSandboxError, match="sess-a"):
            await mgr.ensure_session("sess-a")
        sc = await mgr.ensure_session("sess-b")

        assert sc.container_id == "carapace-sandbox-sess-b-0"
        assert "sess-a" not in mgr._sessions

    @pytest.mark.anyio
    async def test_a_sandbox_at_the_sessions_name_owned_by_another_session_is_never_attached(
        self, tmp_path: Path, db_factory
    ):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_inventory = AsyncMock(
            return_value=[sandbox_listing("sess-a", "carapace-sandbox-sess-a-0", session_id="sess-b")]
        )
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        _seed_session_row(db_factory, tmp_path, "sess-a")

        with pytest.raises(RuntimeError, match="owned by another session"):
            await mgr.ensure_session("sess-a")

        runtime.create_sandbox.assert_not_awaited()
        assert "sess-a" not in mgr._sessions

    @pytest.mark.anyio
    async def test_cleanup_orphaned_sandboxes_removes_every_sandbox_of_an_orphan(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_sandboxes = AsyncMock(
            return_value={
                "gone": ["carapace-sandbox-gone-0", "carapace-sandbox-pool-1-0"],
                "known": ["carapace-sandbox-known-0", "carapace-sandbox-pool-2-0"],
            }
        )
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)

        removed = await mgr.cleanup_orphaned_sandboxes({"known"})

        assert removed == 2
        assert [call.args for call in runtime.destroy_sandbox.await_args_list] == [
            ("gone", "carapace-sandbox-gone", "carapace-sandbox-gone-0"),
            ("gone", "carapace-sandbox-pool-1", "carapace-sandbox-pool-1-0"),
        ]

    @pytest.mark.anyio
    async def test_cleanup_orphaned_sandboxes_uses_live_k8s_resource_name(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.runtime_kind = "kubernetes"
        runtime.list_sandboxes = AsyncMock(return_value={"sess-1": ["carapace-sandbox-warm-1-0"]})
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)

        removed = await mgr.cleanup_orphaned_sandboxes(set())

        assert removed == 1
        runtime.destroy_sandbox.assert_awaited_once_with(
            "sess-1",
            "carapace-sandbox-warm-1",
            "carapace-sandbox-warm-1-0",
        )


# ── ApprovalSource type ─────────────────────────────────────────────


class TestApprovalSource:
    def test_skill_is_valid(self):
        source: ApprovalSource = "skill"
        assert source == "skill"

    def test_bypass_is_valid(self):
        source: ApprovalSource = "bypass"
        assert source == "bypass"

    def test_all_values(self):
        valid: set[str] = {"safe-list", "sentinel", "user", "skill", "bypass", "unknown"}
        for v in valid:
            source: ApprovalSource = v  # type: ignore[assignment]
            assert source in valid


# ── Per-exec notification dedupe ─────────────────────────────────────


class TestExecNotificationDedupe:
    def _make_manager(self, tmp_path: Path, db_factory) -> SandboxManager:
        runtime = make_runtime_mock()
        return _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)

    # -- domain notifications --

    def test_domain_denied_not_deduped(self, tmp_path: Path, db_factory):
        """Every denied request shows, also a repeated one."""
        mgr = self._make_manager(tmp_path, db_factory)
        calls: list[tuple] = []
        mgr._domain_notify_cbs["s1"] = lambda *a: calls.append(a)
        mgr.notify_domain_access("s1", "evil.com", False)
        mgr.notify_domain_access("s1", "evil.com", False)
        assert len(calls) == 2

    def test_a_policy_refusal_carries_its_reason(self, tmp_path: Path, db_factory):
        """An internal destination is refused by policy, not by a reviewer; the UI shows why."""
        mgr = self._make_manager(tmp_path, db_factory)
        calls: list[tuple] = []
        mgr._domain_notify_cbs["s1"] = lambda *a: calls.append(a)
        mgr.notify_domain_access("s1", "nas.example", False, "nas.example is internal.")
        assert calls == [("nas.example", "[denied] nas.example", "policy", "deny", "nas.example is internal.")]

    # -- credential dedupe --

    def test_a_policy_denial_outside_an_exec_never_counts_as_a_repeat(self, tmp_path: Path, db_factory):
        mgr = self._make_manager(tmp_path, db_factory)
        assert mgr.credential_policy_denial_repeats("s1", ["dev/token"]) is False
        assert mgr.credential_policy_denial_repeats("s1", ["dev/token"]) is False

    def test_a_policy_denial_repeats_for_the_same_vault_paths_of_an_exec(self, tmp_path: Path, db_factory):
        mgr = self._make_manager(tmp_path, db_factory)
        mgr._exec_policy_denied_credentials["s1"] = set()
        assert mgr.credential_policy_denial_repeats("s1", ["dev/token"]) is False
        assert mgr.credential_policy_denial_repeats("s1", ["dev/token"]) is True
        assert mgr.credential_policy_denial_repeats("s1", ["dev/other"]) is False
        assert mgr.credential_policy_denial_repeats("s1", ["dev/token", "dev/other"]) is False
        # The same set of paths, whatever order the request names them in.
        assert mgr.credential_policy_denial_repeats("s1", ["dev/other", "dev/token"]) is True

    def test_cleanup_clears_the_recorded_policy_denials(self, tmp_path: Path, db_factory):
        mgr = self._make_manager(tmp_path, db_factory)
        mgr._exec_policy_denied_credentials["s1"] = {frozenset({"dev/token"})}
        mgr._cleanup_tracking("s1")
        assert "s1" not in mgr._exec_policy_denied_credentials

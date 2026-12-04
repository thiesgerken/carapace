"""Per-user sandbox limit: counting and enforcement on sandbox start."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from carapace.git.store import GitStore
from carapace.knowledge import KnowledgeRepoHandle
from carapace.sandbox.manager import SandboxLimitError, SandboxManager
from carapace.sandbox.runtime import SandboxListing
from carapace.sandbox.state import load_sandbox_snapshot
from carapace.session.manager import SessionManager
from tests.runtime_mocks import make_runtime_mock, sandbox_listing
from tests.session_helpers import owned_session


def _manager(tmp_path: Path, db_factory, *, retained: set[str], max_per_user: int) -> SandboxManager:
    runtime = make_runtime_mock()
    # Suspended Docker sandboxes, which are only their workspace, and a pool member, which holds no session.
    runtime.list_inventory = AsyncMock(
        return_value=[
            sandbox_listing(sid, f"{sid}-0")
            if sid.startswith("pool-")
            else SandboxListing(
                sandbox_id=sid,
                name=f"sessions/{sid}/workspace",
                container_id=None,
                session_id=sid,
                pool=False,
                status="scaled_down",
                image=None,
                created_at=None,
            )
            for sid in sorted(retained)
        ]
    )
    runtime.logs = AsyncMock(return_value="carapace sandbox ready")
    handle = KnowledgeRepoHandle(
        owner="thies",
        knowledge_dir=tmp_path,
        git_store=GitStore(tmp_path),
    )
    mgr = SandboxManager(
        runtime=runtime,
        server_host="172.18.0.1",
        network_name="carapace-sandbox-default",
        data_dir=tmp_path,
        knowledge_repo_for_session=lambda _session_id: handle,
        session_factory=db_factory,
        max_sandboxes_per_user=max_per_user,
    )
    return mgr


@pytest.fixture
def seeded_sessions(tmp_path: Path, db_factory) -> None:
    sessions = SessionManager(db_factory, tmp_path)
    for session_id in ("thies-1", "thies-2", "thies-new"):
        owned_session(sessions, session_id, "thies")
    owned_session(sessions, "other-1", "other")


# Retained: two of thies' sessions, another user's, and an unclaimed warm-pool member.
_RETAINED = {"thies-1", "thies-2", "other-1", "pool-0123456789ab"}


@pytest.mark.anyio
@pytest.mark.usefixtures("seeded_sessions")
async def test_count_excludes_other_users_and_warm_pool(tmp_path: Path, db_factory) -> None:
    mgr = _manager(tmp_path, db_factory, retained=_RETAINED, max_per_user=2)

    assert await mgr.count_user_sandboxes("thies") == 2
    assert await mgr.count_user_sandboxes("other") == 1


@pytest.mark.anyio
@pytest.mark.usefixtures("seeded_sessions")
async def test_new_sandbox_refused_at_limit(tmp_path: Path, db_factory) -> None:
    mgr = _manager(tmp_path, db_factory, retained=_RETAINED, max_per_user=2)

    with pytest.raises(SandboxLimitError, match="You have 2/2 sandboxes"):
        await mgr.ensure_session("thies-new")

    mgr._runtime.create_sandbox.assert_not_awaited()
    mgr._runtime.claim_warm_sandbox.assert_not_awaited()
    assert load_sandbox_snapshot(db_factory, "thies-new") is None


@pytest.mark.anyio
@pytest.mark.usefixtures("seeded_sessions")
async def test_resuming_retained_sandbox_allowed_at_limit(tmp_path: Path, db_factory) -> None:
    mgr = _manager(tmp_path, db_factory, retained=_RETAINED, max_per_user=2)

    # Docker resumes a suspended sandbox by recreating its container.
    sc = await mgr.ensure_session("thies-1")

    assert sc.session_id == "thies-1"
    mgr._runtime.create_sandbox.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.usefixtures("seeded_sessions")
@pytest.mark.parametrize("max_per_user", [3, 0])
async def test_new_sandbox_allowed_below_limit_or_when_off(tmp_path: Path, db_factory, max_per_user: int) -> None:
    mgr = _manager(tmp_path, db_factory, retained=_RETAINED, max_per_user=max_per_user)

    sc = await mgr.ensure_session("thies-new")

    assert sc.session_id == "thies-new"


@pytest.mark.anyio
@pytest.mark.usefixtures("seeded_sessions")
async def test_reset_of_suspended_sandbox_destroys_its_storage(tmp_path: Path, db_factory) -> None:
    mgr = _manager(tmp_path, db_factory, retained=_RETAINED, max_per_user=2)

    # Suspended: no tracked container and none left in the runtime, only kept storage.
    await mgr.reset_session("thies-1")

    mgr._runtime.destroy_sandbox.assert_awaited_once_with("thies-1", "carapace-sandbox-thies-1", None)

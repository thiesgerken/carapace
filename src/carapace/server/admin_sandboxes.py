from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..sandbox.overview import SandboxOverviewEntry
from ..sandbox.state import SandboxSession, load_sandbox_sessions
from .auth import require
from .state import server_module

server = server_module()

router = APIRouter()


class AdminSandbox(SandboxOverviewEntry):
    session_title: str | None = None
    # A session's sandbox without a live disk value (not running, or not measured yet) shows the workspace usage
    # measured after the session's last turn or scale-down instead, taken at disk_measured_at.
    disk_measured_at: datetime | None = None
    # The provisioned workspace volume on Kubernetes; Docker workspaces have no limit.
    disk_limit_bytes: int | None = None


def _admin_sandbox(entry: SandboxOverviewEntry, session: SandboxSession | None) -> AdminSandbox:
    sandbox = AdminSandbox(**entry.model_dump())
    # None for a pool member, and for a sandbox whose session row is gone (an orphan the next start cleans up).
    if session is None:
        return sandbox
    sandbox.user, sandbox.session_title = session.user, session.title
    snapshot = session.snapshot
    if snapshot is None:
        return sandbox
    sandbox.disk_limit_bytes = snapshot.provisioned_bytes
    if sandbox.disk_bytes is None and snapshot.last_measured_used_bytes is not None:
        sandbox.disk_bytes, sandbox.disk_measured_at = snapshot.last_measured_used_bytes, snapshot.last_measured_at
    return sandbox


@router.get("/admin/sandboxes", response_model=list[AdminSandbox])
async def list_admin_sandboxes(
    _admin: Annotated[UserIdentity, Depends(require(Scope.admin, Access.read))],
) -> list[AdminSandbox]:
    """Every sandbox of this instance with its session and user, read-only."""
    entries = await server._engine.sandbox_mgr.overview()
    session_ids = {entry.session_id for entry in entries if entry.session_id}
    sessions = load_sandbox_sessions(server._session_factory, session_ids)
    return [_admin_sandbox(entry, sessions.get(entry.session_id) if entry.session_id else None) for entry in entries]

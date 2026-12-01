from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..sandbox.overview import SandboxOverviewEntry
from ..sandbox.state import session_owners_and_titles
from .auth import require
from .state import server_module

server = server_module()

router = APIRouter()


class AdminSandbox(SandboxOverviewEntry):
    session_title: str | None = None


@router.get("/admin/sandboxes", response_model=list[AdminSandbox])
async def list_admin_sandboxes(
    _admin: Annotated[UserIdentity, Depends(require(Scope.admin, Access.read))],
) -> list[AdminSandbox]:
    """Every sandbox of this instance with its session and user, read-only."""
    entries = await server._engine.sandbox_mgr.overview()
    sessions = session_owners_and_titles(
        server._session_factory, {entry.session_id for entry in entries if entry.session_id}
    )
    result: list[AdminSandbox] = []
    for entry in entries:
        if entry.session_id is None:
            result.append(AdminSandbox(**entry.model_dump()))
            continue
        # None for a sandbox whose session row is gone (an orphan the next start cleans up).
        user, title = sessions.get(entry.session_id, (None, None))
        result.append(AdminSandbox(**entry.model_dump(exclude={"user"}), user=user, session_title=title))
    return result

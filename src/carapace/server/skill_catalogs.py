"""Skill catalogs: discovering skills in other skills flakes, and managing skills/catalogs.json."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..builder.models import FlakeRef
from ..builder.skill_catalogs import (
    CATALOGS_PATH,
    CatalogsRefusedError,
    CatalogsView,
    catalogs_at_head,
    catalogs_text,
    with_catalog,
    without_catalog,
)
from ..git.store import ConcurrentChangeError
from .auth import require, require_browser_session
from .knowledge import commit_author
from .state import server_module

server = server_module()

router = APIRouter()


@router.get("/knowledge/skills/catalogs")
async def get_skill_catalogs(
    user: Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.read))],
) -> CatalogsView:
    """The skills of every catalog as last read; reading starts for catalogs never read. Poll while `refreshing`."""
    root = server._knowledge_repo_registry.get_for_user(user.username).knowledge_dir.resolve()
    return await server._skill_catalogs.view(root)


@router.post("/knowledge/skills/catalogs/refresh")
async def refresh_skill_catalogs(
    user: Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.write))],
) -> CatalogsView:
    """Read every catalog again; poll `GET /knowledge/skills/catalogs` until `refreshing` is false."""
    root = server._knowledge_repo_registry.get_for_user(user.username).knowledge_dir.resolve()
    server._skill_catalogs.start(root)
    return await server._skill_catalogs.view(root)


class CatalogChange(BaseModel):
    ref: FlakeRef


async def _commit_catalogs(user: UserIdentity, change: CatalogChange, *, add: bool) -> CatalogsView:
    """Commit skills/catalogs.json with *change*'s catalog added or removed, as the user, then push and read the
    catalogs again.

    A browser session only: an API key a skill hands the agent in a sandbox would let the agent point the user's
    Discover tab at skills of its choosing.
    """
    handle = server._knowledge_repo_registry.get_for_user(user.username)
    root = handle.knowledge_dir.resolve()
    try:
        current = await catalogs_at_head(root)
        refs = with_catalog(current.refs, change.ref) if add else without_catalog(current.refs, change.ref)
        verb = "add" if add else "remove"
        await handle.git_store.commit_replacing(
            {CATALOGS_PATH: catalogs_text(refs)},
            unchanged={CATALOGS_PATH: current.blob},
            message=f"🔧 skills: {verb} catalog {change.ref}",
            author=commit_author(user),
        )
    except (CatalogsRefusedError, ConcurrentChangeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await server._after_push(user.username)
    server._skill_catalogs.start(root)
    return await server._skill_catalogs.view(root)


@router.post("/knowledge/skills/catalogs")
async def add_skill_catalog(
    change: CatalogChange,
    user: Annotated[UserIdentity, Depends(require_browser_session)],
) -> CatalogsView:
    return await _commit_catalogs(user, change, add=True)


# A query parameter, not a path segment: a flake ref holds slashes and a query of its own, and proxies on the way
# decode or refuse a percent-encoded slash in a path.
@router.delete("/knowledge/skills/catalogs")
async def remove_skill_catalog(
    ref: FlakeRef,
    user: Annotated[UserIdentity, Depends(require_browser_session)],
) -> CatalogsView:
    return await _commit_catalogs(user, CatalogChange(ref=ref), add=False)

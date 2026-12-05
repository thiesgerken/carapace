"""Every sandbox of this instance for the admin overview: what the runtime lists, with the newest stats sample."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from .hot import HotSandbox
from .runtime import SandboxListing, SandboxListingStatus
from .stats import SandboxStatsHistory

# `hot`: a pool member pre-assigned to a user; `assigned`: a session's sandbox that has a container or pod;
# `scaled_down`: one that kept only its storage.
SandboxKind = Literal["hot", "warm", "assigned", "scaled_down"]

_KIND_ORDER: dict[SandboxKind, int] = {"assigned": 0, "hot": 1, "warm": 2, "scaled_down": 3}


class SandboxOverviewEntry(BaseModel):
    sandbox_id: str
    name: str
    kind: SandboxKind
    status: SandboxListingStatus
    session_id: str | None
    # A hot member's user here; a session sandbox's owner is joined from the session table by the route.
    user: str | None = None
    image: str | None
    # Runs another image than the configured one: a pool member is replaced, a session's sandbox switches
    # when it next starts or scales up from zero.
    stale: bool
    created_at: datetime | None
    # From the newest stats sample, only while the sandbox runs: the history outlives a stop or scale-down by a
    # day. None for a sandbox that is not sampled (pool members, sandboxes that are not running, sandboxes of
    # sessions this server has not attached since its start).
    cpu_percent: float | None = None
    cpu_cores: float | None = None
    memory_bytes: int | None = None
    memory_limit_bytes: int | None = None
    disk_bytes: int | None = None
    # A hot member's prefetch: skills whose closures are in its store, of its user's recently used ones.
    # None before its first prefetch and for every other kind.
    prefetch_done: int | None = None
    prefetch_total: int | None = None


def _kind(listing: SandboxListing, hot: dict[str, HotSandbox]) -> SandboxKind:
    if listing.pool:
        return "hot" if listing.sandbox_id in hot else "warm"
    return "scaled_down" if listing.status == "scaled_down" else "assigned"


def sandbox_overview(
    listings: list[SandboxListing],
    history: SandboxStatsHistory,
    base_image: str,
    now: datetime,
    *,
    hot: dict[str, HotSandbox],
) -> list[SandboxOverviewEntry]:
    """Session sandboxes that are up first, then the pool (hot before warm), then scaled-down ones; newest first
    within each. *hot* holds the hot members by sandbox id."""
    entries: list[SandboxOverviewEntry] = []
    for listing in listings:
        member = hot.get(listing.sandbox_id) if listing.pool else None
        entry = SandboxOverviewEntry(
            sandbox_id=listing.sandbox_id,
            name=listing.name,
            kind=_kind(listing, hot),
            status=listing.status,
            session_id=listing.session_id,
            user=member.repo if member else None,
            image=listing.image,
            stale=listing.image is not None and listing.image != base_image,
            created_at=listing.created_at,
        )
        if member is not None and member.prefetch_total is not None:
            entry.prefetch_done, entry.prefetch_total = member.prefetch_done, member.prefetch_total
        stats = history.window(listing.session_id, "10m", now) if listing.session_id else None
        if entry.kind == "assigned" and listing.status == "running" and stats is not None and stats.latest:
            entry.cpu_percent = stats.latest.cpu_percent
            entry.cpu_cores = stats.cpu_cores
            entry.memory_bytes = stats.latest.memory_bytes
            entry.memory_limit_bytes = stats.memory_limit_bytes
            entry.disk_bytes = stats.latest.disk_bytes
        entries.append(entry)
    entries.sort(key=lambda e: -(e.created_at.timestamp()) if e.created_at else 0)
    entries.sort(key=lambda e: _KIND_ORDER[e.kind])
    return entries

"""Hot sandboxes: warm-pool members pre-assigned to an active user before any session exists.

A hot sandbox has its user's knowledge repo cloned already, so a new session of that user claims it and only
pulls what changed since. It clones with a pre-session token that is bound to the user and the sandbox, lives
in memory only, and reads exactly that user's repo; the claim switches the clone to the session's credentials
and revokes it. A server restart loses the tokens, so the next pool pass destroys the hot members it finds by
label and refills the pool.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class HotKnobs:
    max_total: int
    per_user: int


HOT_OFF = HotKnobs(max_total=0, per_user=1)


@dataclass
class HotSandbox:
    """A pool member pre-assigned to *repo*, its user's knowledge repo (named after the user)."""

    sandbox_id: str
    repo: str
    container_id: str
    # Set once the clone is done; only a ready member is claimed.
    ready: bool = False


@dataclass(frozen=True, slots=True)
class PreSessionGrant:
    """What a pre-session token may do: fetch *repo* from inside *sandbox_id*, nothing else."""

    repo: str
    sandbox_id: str


class PreSessionTokens:
    """The pre-session tokens of hot sandboxes, in memory only.

    A token authenticates as Basic credentials ``<sandbox_id>:<token>``. Every scope it grants is checked where
    it is used (the Git HTTP handler); this registry only says whose it is.
    """

    def __init__(self) -> None:
        self._grants: dict[str, tuple[str, PreSessionGrant]] = {}

    def issue(self, sandbox_id: str, repo: str) -> str:
        token = secrets.token_hex(16)
        self._grants[sandbox_id] = (token, PreSessionGrant(repo=repo, sandbox_id=sandbox_id))
        return token

    def lookup(self, principal: str, token: str) -> PreSessionGrant | None:
        entry = self._grants.get(principal)
        if entry is None or not secrets.compare_digest(entry[0], token):
            return None
        return entry[1]

    def revoke(self, sandbox_id: str) -> None:
        self._grants.pop(sandbox_id, None)


def hot_assignments(active_repos: list[str], knobs: HotKnobs) -> list[str]:
    """One repo per hot sandbox to hold: *per_user* for each active user, most recent first, up to *max_total*."""
    return [repo for repo in active_repos for _ in range(knobs.per_user)][: knobs.max_total]

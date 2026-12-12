from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class SandboxGitStatus(BaseModel):
    """Ahead/behind of the sandbox ``/workspace`` clone vs the backend repo (B1)."""

    running: bool = True
    branch: str | None = None
    upstream: bool = False
    ahead: int | None = None
    behind: int | None = None
    fetched: bool = False


class GlobalGitStatus(BaseModel):
    """Ahead/behind of the backend per-user repo vs the external remote (B2)."""

    remote_configured: bool = False
    ahead: int = 0
    behind: int = 0
    # Short hash and subject of the local HEAD; None while the repo has no commits.
    head: str | None = None
    head_subject: str | None = None


class SessionArtifactChange(BaseModel):
    """What one session's commits did to an artifact's ``index.html``."""

    slug: str
    created: bool
    last_changed: datetime


class FileCommit(BaseModel):
    """Newest commit touching a given path."""

    # Full hash for copying; `short` is git's own abbreviation, which is repo-dependent
    # and so cannot be reproduced by truncating the full one.
    hash: str
    short: str
    subject: str
    committed_at: datetime


class TouchedPath(BaseModel):
    """A path a push changes, with its line counts."""

    path: str
    # None for what git does not diff by line: binary files and those over `core.bigFileThreshold`.
    added: int | None
    removed: int | None


class FlakeLockChange(BaseModel):
    path: str
    # None where the lock does not exist on that side of the push.
    old: str | None
    new: str | None


class PushedChange(BaseModel):
    """What a push changes, as the pre-receive hook sends it: each part is capped, and what is missing is counted."""

    commits: str
    # Commits missing from `commits`, including one whose line was cut.
    commits_left_out: int
    paths: list[TouchedPath]
    paths_left_out: int
    # The names under artifacts/ over all touched paths, also those left out; None if there are too many to list.
    artifacts: list[str] | None
    diff: str
    diff_truncated: bool
    flake_locks: list[FlakeLockChange]
    flake_locks_left_out: int


class GitActionResult(BaseModel):
    """Result of a pull/push action."""

    ok: bool
    message: str
    denied: bool = False

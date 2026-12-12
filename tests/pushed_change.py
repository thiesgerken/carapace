from __future__ import annotations

from carapace.models.git import PushedChange, TouchedPath


def pushed_change(*paths: str) -> PushedChange:
    """What the pre-receive hook sends for a small push that changes one line in each of *paths*."""
    return PushedChange(
        commits="abc fix",
        commits_left_out=0,
        paths=[TouchedPath(path=path, added=1, removed=1) for path in paths],
        paths_left_out=[],
        artifacts=[],
        diff="diff",
        diff_truncated=False,
        flake_locks=[],
        skipped_flake_locks=[],
        more_skipped_flake_locks=0,
    )

"""The admin sandbox overview: kinds, staleness, the newest stats sample, ordering, and the admin route."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from carapace.sandbox.hot import HotSandbox
from carapace.sandbox.overview import sandbox_overview
from carapace.sandbox.runtime import SandboxListing
from carapace.sandbox.stats import CgroupReading, SandboxStatsHistory

_NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def _listing(sandbox_id: str, **kwargs: object) -> SandboxListing:
    fields: dict[str, object] = {
        "sandbox_id": sandbox_id,
        "name": f"carapace-sandbox-{sandbox_id}",
        "container_id": f"carapace-sandbox-{sandbox_id}-0",
        "session_id": sandbox_id,
        "pool": False,
        "status": "running",
        "image": "sandbox:2",
        "created_at": _NOW - timedelta(hours=1),
    }
    return SandboxListing.model_validate(fields | kwargs)


def _reading(usage_usec: int) -> CgroupReading:
    return CgroupReading(
        usage_usec=usage_usec,
        memory_bytes=300_000_000,
        unreclaimable_bytes=200_000_000,
        memory_limit_bytes=2**31,
        cpu_cores=2,
    )


def test_the_overview_sorts_by_kind_and_age_marks_stale_images_and_names_hot_users() -> None:
    listings = [
        _listing("sess-old", image="sandbox:1", created_at=_NOW - timedelta(days=2), status="scaled_down"),
        _listing("pool-1", session_id=None, pool=True, image="sandbox:1"),
        _listing("sess-a", created_at=_NOW - timedelta(hours=3)),
        _listing("sess-b", created_at=_NOW - timedelta(minutes=5)),
        _listing("sess-docker", image=None, created_at=None, status="scaled_down"),
    ]

    listings.append(_listing("pool-2", session_id=None, pool=True, created_at=_NOW - timedelta(minutes=1)))
    entries = sandbox_overview(
        listings,
        SandboxStatsHistory(),
        "sandbox:2",
        _NOW,
        hot={"pool-2": HotSandbox(sandbox_id="pool-2", repo="demo", container_id="pool-2-0")},
    )

    assert [(e.sandbox_id, e.kind, e.user, e.stale) for e in entries] == [
        ("sess-b", "assigned", None, False),
        ("sess-a", "assigned", None, False),
        ("pool-2", "hot", "demo", False),
        ("pool-1", "warm", None, True),
        ("sess-old", "scaled_down", None, True),
        ("sess-docker", "scaled_down", None, False),
    ]


def test_a_hot_member_shows_its_prefetch_progress_once_it_has_a_plan() -> None:
    listings = [_listing(sid, session_id=None, pool=True) for sid in ("pool-1", "pool-2")]
    prefetching = HotSandbox(sandbox_id="pool-1", repo="demo", container_id="pool-1-0", ready=True)
    prefetching.prefetch_done, prefetching.prefetch_total = 2, 3
    cloning = HotSandbox(sandbox_id="pool-2", repo="demo", container_id="pool-2-0")

    entries = sandbox_overview(
        listings, SandboxStatsHistory(), "sandbox:2", _NOW, hot={"pool-1": prefetching, "pool-2": cloning}
    )

    assert {e.sandbox_id: (e.prefetch_done, e.prefetch_total) for e in entries} == {
        "pool-1": (2, 3),
        "pool-2": (None, None),
    }


def test_a_sampled_session_sandbox_carries_its_newest_cpu_memory_and_disk() -> None:
    history = SandboxStatsHistory()
    history.record("sess-a", "sess-a-0", _reading(0), None, _NOW - timedelta(seconds=10))
    history.record("sess-a", "sess-a-0", _reading(5_000_000), 40_000_000, _NOW)

    (entry,) = sandbox_overview([_listing("sess-a")], history, "sandbox:2", _NOW, hot={})

    assert entry.cpu_percent == 25.0
    assert entry.cpu_cores == 2
    assert entry.memory_bytes == 300_000_000
    assert entry.memory_limit_bytes == 2**31
    assert entry.disk_bytes == 40_000_000


@pytest.mark.parametrize("status", ["starting", "stopped", "scaled_down"])
def test_a_sandbox_that_is_not_running_shows_no_old_sample(status: str) -> None:
    history = SandboxStatsHistory()
    history.record("sess-a", "sess-a-0", _reading(0), None, _NOW - timedelta(hours=2, seconds=10))
    history.record("sess-a", "sess-a-0", _reading(5_000_000), 40_000_000, _NOW - timedelta(hours=2))

    (entry,) = sandbox_overview([_listing("sess-a", status=status)], history, "sandbox:2", _NOW, hot={})

    assert entry.cpu_percent is None
    assert entry.memory_bytes is None
    assert entry.disk_bytes is None

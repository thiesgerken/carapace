"""The admin sandbox overview: kinds, staleness, the newest stats sample, ordering, and the admin route."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from carapace.sandbox.overview import sandbox_overview
from carapace.sandbox.runtime import SandboxListing
from carapace.sandbox.stats import CgroupReading, SandboxStatsHistory

_NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def _listing(sandbox_id: str, **kwargs: object) -> SandboxListing:
    fields: dict[str, object] = {
        "sandbox_id": sandbox_id,
        "name": f"carapace-sandbox-{sandbox_id}",
        "session_id": sandbox_id,
        "pool": False,
        "status": "running",
        "image": "sandbox:2",
        "created_at": _NOW - timedelta(hours=1),
    }
    return SandboxListing.model_validate(fields | kwargs)


def _reading(usage_usec: int) -> CgroupReading:
    return CgroupReading(usage_usec=usage_usec, memory_bytes=300_000_000, memory_limit_bytes=2**31, cpu_cores=2)


def test_the_overview_sorts_by_kind_and_age_and_marks_stale_images() -> None:
    listings = [
        _listing("sess-old", image="sandbox:1", created_at=_NOW - timedelta(days=2), status="scaled_down"),
        _listing("pool-1", session_id=None, pool=True, image="sandbox:1"),
        _listing("sess-a", created_at=_NOW - timedelta(hours=3)),
        _listing("sess-b", created_at=_NOW - timedelta(minutes=5)),
        _listing("sess-docker", image=None, created_at=None, status="scaled_down"),
    ]

    entries = sandbox_overview(listings, SandboxStatsHistory(), "sandbox:2", _NOW)

    assert [(e.sandbox_id, e.kind, e.stale) for e in entries] == [
        ("sess-b", "assigned", False),
        ("sess-a", "assigned", False),
        ("pool-1", "warm", True),
        ("sess-old", "scaled_down", True),
        ("sess-docker", "scaled_down", False),
    ]


def test_a_sampled_session_sandbox_carries_its_newest_cpu_and_memory() -> None:
    history = SandboxStatsHistory()
    history.record("sess-a", "sess-a-0", _reading(0), None, _NOW - timedelta(seconds=10))
    history.record("sess-a", "sess-a-0", _reading(5_000_000), None, _NOW)

    (entry,) = sandbox_overview([_listing("sess-a")], history, "sandbox:2", _NOW)

    assert entry.cpu_percent == 25.0
    assert entry.cpu_cores == 2
    assert entry.memory_bytes == 300_000_000
    assert entry.memory_limit_bytes == 2**31


@pytest.mark.parametrize("status", ["starting", "stopped", "scaled_down"])
def test_a_sandbox_that_is_not_running_shows_no_old_sample(status: str) -> None:
    history = SandboxStatsHistory()
    history.record("sess-a", "sess-a-0", _reading(0), None, _NOW - timedelta(hours=2, seconds=10))
    history.record("sess-a", "sess-a-0", _reading(5_000_000), None, _NOW - timedelta(hours=2))

    (entry,) = sandbox_overview([_listing("sess-a", status=status)], history, "sandbox:2", _NOW)

    assert entry.cpu_percent is None
    assert entry.memory_bytes is None

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from carapace.database.models import SkillUsageRow, User
from carapace.models.user import UserConfig
from carapace.skill_usage import SkillUsageStore

NOW = datetime.now(tz=UTC)


@pytest.fixture
def store(db_factory) -> SkillUsageStore:
    with db_factory.begin() as db:
        for name in ("alice", "bob"):
            db.add(
                User(
                    username=name,
                    password_hash="x",
                    config=UserConfig(),
                    created_at=NOW,
                    updated_at=NOW,
                    password_changed_at=NOW,
                )
            )
    return SkillUsageStore(db_factory)


def _used_at(db_factory, user: str, skill: str, when: datetime) -> None:
    with db_factory.begin() as db:
        db.merge(SkillUsageRow(user=user, skill=skill, last_used_at=when))


def test_lists_the_skills_used_within_the_window_most_recent_first(store: SkillUsageStore, db_factory) -> None:
    _used_at(db_factory, "alice", "weather", NOW - timedelta(days=2))
    _used_at(db_factory, "alice", "calendar", NOW - timedelta(days=1))
    _used_at(db_factory, "alice", "stale", NOW - timedelta(days=31))
    _used_at(db_factory, "bob", "tracker", NOW - timedelta(hours=1))

    assert store.used_within("alice", timedelta(days=30)) == ["calendar", "weather"]

    store.record("bob", "notes")

    assert store.used_within("bob", timedelta(days=30)) == ["notes", "tracker"]


def test_using_a_skill_again_moves_it_to_the_front(store: SkillUsageStore, db_factory) -> None:
    _used_at(db_factory, "alice", "weather", NOW - timedelta(days=40))
    _used_at(db_factory, "alice", "calendar", NOW - timedelta(days=1))

    store.record("alice", "weather")

    assert store.used_within("alice", timedelta(days=30)) == ["weather", "calendar"]
    with db_factory() as db:
        assert db.query(SkillUsageRow).filter_by(user="alice", skill="weather").count() == 1

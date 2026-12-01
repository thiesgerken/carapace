from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from .database.engine import SessionFactory
from .database.models import SkillUsageRow


class SkillUsageStore:
    """When each user last activated each skill with ``read_skill``. Hot sandboxes prefetch what was used recently."""

    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def record(self, user: str, skill: str) -> None:
        now = datetime.now(tz=UTC)
        with self._session_factory.begin() as db:
            row = db.get(SkillUsageRow, (user, skill))
            if row is None:
                db.add(SkillUsageRow(user=user, skill=skill, last_used_at=now))
            else:
                row.last_used_at = now

    def used_within(self, user: str, window: timedelta) -> list[str]:
        """The skills ``user`` activated within ``window``, most recently used first."""
        since = datetime.now(tz=UTC) - window
        with self._session_factory() as db:
            return list(
                db.scalars(
                    select(SkillUsageRow.skill)
                    .where(SkillUsageRow.user == user, SkillUsageRow.last_used_at >= since)
                    .order_by(SkillUsageRow.last_used_at.desc())
                )
            )

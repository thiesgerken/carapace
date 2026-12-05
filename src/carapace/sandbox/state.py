from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from loguru import logger
from sqlalchemy import func, select

from ..database.engine import SessionFactory
from ..database.models import SessionRow
from .snapshot import SessionSandboxSnapshot

__all__ = [
    "SessionSandboxSnapshot",
    "clear_sandbox_snapshot",
    "count_owned_sessions",
    "load_sandbox_snapshot",
    "save_sandbox_snapshot",
    "session_owner",
]


def load_sandbox_snapshot(session_factory: SessionFactory, session_id: str) -> SessionSandboxSnapshot | None:
    with session_factory() as db:
        row = db.get(SessionRow, session_id)
        return row.sandbox_snapshot if row is not None else None


def save_sandbox_snapshot(session_factory: SessionFactory, session_id: str, snapshot: SessionSandboxSnapshot) -> None:
    with session_factory.begin() as db:
        row = db.get(SessionRow, session_id)
        if row is None:
            logger.warning(f"Cannot persist sandbox snapshot: session {session_id} not found")
            return
        row.sandbox_snapshot = snapshot


def clear_sandbox_snapshot(session_factory: SessionFactory, session_id: str) -> None:
    with session_factory.begin() as db:
        row = db.get(SessionRow, session_id)
        if row is not None:
            row.sandbox_snapshot = None


def session_owner(session_factory: SessionFactory, session_id: str) -> str:
    with session_factory() as db:
        user = db.scalar(select(SessionRow.user).where(SessionRow.session_id == session_id))
    if not user:
        raise LookupError(f"Session {session_id} has no owner")
    return user


@dataclass(frozen=True)
class SandboxSession:
    """What the admin sandbox overview shows of a sandbox's session."""

    user: str
    title: str | None
    snapshot: SessionSandboxSnapshot | None


def load_sandbox_sessions(session_factory: SessionFactory, session_ids: set[str]) -> dict[str, SandboxSession]:
    """The session of each of *session_ids* that has a session row."""
    if not session_ids:
        return {}
    stmt = select(SessionRow.session_id, SessionRow.user, SessionRow.title, SessionRow.sandbox_snapshot).where(
        SessionRow.session_id.in_(session_ids)
    )
    with session_factory() as db:
        return {
            session_id: SandboxSession(user=user, title=title, snapshot=snapshot)
            for session_id, user, title, snapshot in db.execute(stmt)
        }


def users_by_recent_activity(session_factory: SessionFactory, since: datetime) -> list[str]:
    """Users with a session active since *since*, the most recently active first."""
    last_active = func.max(SessionRow.last_active)
    stmt = (
        select(SessionRow.user)
        .group_by(SessionRow.user)
        .having(last_active >= since)
        .order_by(last_active.desc(), SessionRow.user)
    )
    with session_factory() as db:
        return [user for user in db.scalars(stmt) if user]


def count_owned_sessions(session_factory: SessionFactory, user: str, session_ids: set[str]) -> int:
    """Count how many of *session_ids* belong to *user*; ids without a session row are ignored."""
    if not session_ids:
        return 0
    stmt = (
        select(func.count())
        .select_from(SessionRow)
        .where(SessionRow.user == user, SessionRow.session_id.in_(session_ids))
    )
    with session_factory() as db:
        return db.scalar(stmt) or 0

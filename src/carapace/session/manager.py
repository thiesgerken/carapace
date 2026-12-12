from __future__ import annotations

import re
import secrets
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any

import yaml
from loguru import logger
from pydantic import BaseModel, field_validator
from pydantic_ai import ModelMessage
from sqlalchemy import ColumnElement, Select, and_, case, delete, exists, func, or_, select, tuple_, update

from ..automation_runs import AutomationRunStore
from ..database.engine import SessionFactory, affected_rows
from ..database.models import (
    SandboxTokenRow,
    SessionAuditRow,
    SessionCompactionRow,
    SessionEventRow,
    SessionHistoryRow,
    SessionLlmContextRow,
    SessionLlmRequestRow,
    SessionQueueRow,
    SessionRow,
    SessionSpanRow,
    SessionUsageRow,
)
from ..models.compaction import SessionCompaction
from ..models.session import (
    SessionAttributes,
    SessionBudget,
    SessionOrigin,
    SessionOwner,
    SessionState,
    SessionVisibility,
)
from ..sandbox.state import SessionSandboxSnapshot
from ..spans import Span
from ..usage import LlmContext, LlmRequestLog, LlmRequestState, LlmSource, UsageTracker
from ..usernames import normalize_username
from ..ws_models import QueuedMessage, TurnMessage
from .compaction import split_merged_requests
from .open_approvals import ESCALATION_RESPONSE_FIELDS, TOOL_APPROVAL_REQUEST_ROLE, TOOL_APPROVAL_RESPONSE_ROLE


class SessionMeta(BaseModel):
    user: str

    @field_validator("user", mode="before")
    @classmethod
    def _normalize_user(cls, value: str) -> str:
        return normalize_username(value)


def _to_json_safe(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _to_json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set):
        return [_to_json_safe(item) for item in value]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return repr(value)


def _timestamped_event(event: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    if event.get("timestamp"):
        return event
    stamped = dict(event)
    stamped["timestamp"] = (now or datetime.now(tz=UTC)).isoformat()
    return stamped


def _parse_timestamp(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


_SNIPPET_BEFORE = 40
_SNIPPET_AFTER = 80


@dataclass(frozen=True, slots=True)
class SessionSearchMatch:
    state: SessionState
    snippet: str | None = None


def _event_content() -> ColumnElement[str]:
    return SessionEventRow.data["content"].as_string()


def _message_contains(query: str) -> ColumnElement[bool]:
    """A user or assistant message event whose text contains *query*."""
    role = SessionEventRow.data["role"].as_string()
    content = _event_content()
    return and_(
        or_(role == "assistant", role == "user"),
        content.icontains(query, autoescape=True),
    )


def _snippet_around(text: str, query: str) -> str | None:
    """A one-line excerpt of *text* around the first case-insensitive occurrence of *query*.

    ``None`` when Python's case folding finds no occurrence where the database's did (SQLite and
    Postgres lower-case non-ASCII text differently); the hit then shows without a snippet.
    """
    match = re.search(re.escape(query), text, re.IGNORECASE)
    if match is None:
        return None
    start = max(0, match.start() - _SNIPPET_BEFORE)
    end = min(len(text), match.end() + _SNIPPET_AFTER)
    excerpt = " ".join(text[start:end].split())
    return f"{'…' if start > 0 else ''}{excerpt}{'…' if end < len(text) else ''}"


def _state_columns(state: SessionState) -> dict[str, Any]:
    return {
        "origin": state.origin,
        "owner_kind": state.owner.kind if state.owner is not None else None,
        "owner_id": state.owner.id if state.owner is not None else None,
        "title": state.title,
        "created_at": state.created_at,
        "last_active": state.last_active,
        "archived": state.attributes.archived,
        "pinned": state.attributes.pinned,
        "favorite": state.attributes.favorite,
        "visibility": state.visibility,
        "state": state,
    }


def _background_of(user: str) -> ColumnElement[bool]:
    return and_(SessionRow.user == user, SessionRow.archived.is_(False), SessionRow.visibility == "background")


def _owned_by(owner: SessionOwner | None) -> ColumnElement[bool]:
    """Sessions of *owner*; None: those without one."""
    if owner is None:
        return SessionRow.owner_kind.is_(None)
    return and_(SessionRow.owner_kind == owner.kind, SessionRow.owner_id == owner.id)


def _owner_from_columns(kind: str | None, owner_id: str | None) -> SessionOwner | None:
    return None if kind is None or owner_id is None else SessionOwner.model_validate({"kind": kind, "id": owner_id})


def _unread() -> ColumnElement[bool]:
    return and_(
        SessionRow.last_reply_at.is_not(None),
        or_(SessionRow.last_read_at.is_(None), SessionRow.last_read_at < SessionRow.last_reply_at),
    )


def _failed_rows(sessions: ColumnElement[bool]) -> Select[str]:
    """The ids of *sessions* whose latest finished turn (root span) ended in an error and that are unread."""
    latest = (
        select(SessionSpanRow.session_id, func.max(SessionSpanRow.started_at).label("started_at"))
        .join(SessionRow, SessionRow.session_id == SessionSpanRow.session_id)
        .where(sessions, SessionSpanRow.parent_id.is_(None))
        .group_by(SessionSpanRow.session_id)
        .subquery()
    )
    return (
        select(SessionRow.session_id)
        .join(SessionSpanRow, SessionSpanRow.session_id == SessionRow.session_id)
        .join(
            latest,
            and_(SessionSpanRow.session_id == latest.c.session_id, SessionSpanRow.started_at == latest.c.started_at),
        )
        .where(SessionSpanRow.parent_id.is_(None), SessionSpanRow.status == "error", _unread())
    )


def _queue_rows(session_id: str) -> Select[SessionQueueRow]:
    return select(SessionQueueRow).where(SessionQueueRow.session_id == session_id).order_by(SessionQueueRow.position)


def _queued_message(row: SessionQueueRow) -> QueuedMessage:
    return QueuedMessage(**row.message, id=row.id, send_now=row.send_now, created_at=row.created_at)


def _span_from_row(row: SessionSpanRow) -> Span:
    return Span.model_validate(row, from_attributes=True)


class SessionManager:
    def __init__(
        self,
        session_factory: SessionFactory,
        data_dir: Path,
        on_change: Callable[[], None] | None = None,
    ):
        self._session_factory = session_factory
        self.data_dir = data_dir
        # Per-session workspace dirs (used by the sandbox/git layer) still live on disk.
        self.sessions_dir = data_dir / "sessions"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self._events_lock = RLock()
        self._on_change = on_change
        self.runs = AutomationRunStore(session_factory)

    @property
    def session_factory(self) -> SessionFactory:
        return self._session_factory

    def create_session(
        self,
        origin: SessionOrigin,
        owner: SessionOwner | None = None,
        budget: SessionBudget | None = None,
        *,
        user: str,
        visibility: SessionVisibility = "foreground",
        private: bool = False,
        unattended: bool = False,
        ask_mode: bool = False,
        yolo_mode: bool = False,
    ) -> SessionState:
        now = datetime.now(tz=UTC)
        session_id = f"{now:%Y-%m-%d-%H-%M}-{secrets.token_hex(4)}"
        state = SessionState(
            session_id=session_id,
            origin=origin,
            owner=owner,
            visibility=visibility,
            attributes=SessionAttributes(
                private=private,
                unattended=unattended,
                ask_mode=ask_mode,
                yolo_mode=yolo_mode,
            ),
            approved_operations=[],
            budget=budget.model_copy(deep=True) if budget is not None else SessionBudget(),
            created_at=now,
            last_active=now,
        )
        (self.sessions_dir / session_id).mkdir(parents=True, exist_ok=True)
        with self._session_factory.begin() as db:
            db.add(SessionRow(session_id=session_id, user=normalize_username(user), **_state_columns(state)))
        return state

    def load_meta(self, session_id: str) -> SessionMeta:
        with self._session_factory() as db:
            row = db.get(SessionRow, session_id)
            if row is None or not row.user:
                raise FileNotFoundError(f"Session {session_id} has no owner metadata")
            return SessionMeta(user=row.user)

    def save_meta(self, session_id: str, meta: SessionMeta) -> None:
        """Set the owner of a session whose state is saved."""
        with self._session_factory.begin() as db:
            row = db.get(SessionRow, session_id)
            if row is None:
                raise FileNotFoundError(f"Session {session_id} has no saved state to own")
            row.user = meta.user

    def is_owned_by(self, session_id: str, user: str) -> bool:
        return self.load_meta(session_id).user == user

    def load_state(self, session_id: str) -> SessionState | None:
        with self._session_factory() as db:
            row = db.get(SessionRow, session_id)
            if row is None or row.state is None:
                return None
            return row.state

    def resume_session(self, session_id: str) -> SessionState | None:
        state = self.load_state(session_id)
        if state is not None:
            state.last_active = datetime.now(tz=UTC)
        return state

    def list_sessions(self, *, user: str | None = None) -> list[str]:
        stmt = select(SessionRow.session_id).order_by(SessionRow.last_active.desc())
        if user is not None:
            stmt = stmt.where(SessionRow.user == user)
        with self._session_factory() as db:
            return list(db.scalars(stmt).all())

    def list_session_states_page(
        self, *, user: str, include_archived: bool, offset: int, limit: int
    ) -> tuple[list[SessionState], bool]:
        """One page of the user's foreground sessions, pinned first, then most recently active; archived ones
        come whatever their visibility.

        Archived sessions come after all active ones because the UI lists them in a
        separate trailing section; interleaving them would make that section fill in
        out of order while scrolling. Returns the page's states and whether more rows
        follow. ``offset`` counts rows, so a rare state-less placeholder row still
        advances the cursor.
        """
        foreground = SessionRow.visibility == "foreground"
        stmt = select(SessionRow.state).where(
            SessionRow.user == user, or_(SessionRow.archived, foreground) if include_archived else foreground
        )
        if not include_archived:
            stmt = stmt.where(SessionRow.archived.is_(False))
        stmt = (
            stmt.order_by(
                SessionRow.archived, SessionRow.pinned.desc(), SessionRow.last_active.desc(), SessionRow.session_id
            )
            .offset(offset)
            .limit(limit + 1)
        )
        with self._session_factory() as db:
            rows = list(db.scalars(stmt).all())
        return [state for state in rows[:limit] if state is not None], len(rows) > limit

    def list_owner_page(
        self,
        *,
        user: str,
        owner: SessionOwner | None,
        visibility: SessionVisibility | None,
        include_archived: bool,
        after: tuple[datetime, str] | None,
        limit: int,
    ) -> tuple[list[SessionState], tuple[datetime, str] | None]:
        """One page of *owner*'s sessions (None: the chats without owner), newest first: of one *visibility* or of
        both, archived ones only with *include_archived*.

        Keyset-paged on (last_active, session_id), since sessions arriving at the top between two pages would shift
        an offset. Returns the page's states and the key to continue *after*, None on the last page.
        """
        stmt = select(SessionRow.state).where(SessionRow.user == user, _owned_by(owner))
        if visibility is not None:
            stmt = stmt.where(SessionRow.visibility == visibility)
        if not include_archived:
            stmt = stmt.where(SessionRow.archived.is_(False))
        if after is not None:
            stmt = stmt.where(tuple_(SessionRow.last_active, SessionRow.session_id) < tuple_(*after))
        stmt = stmt.order_by(SessionRow.last_active.desc(), SessionRow.session_id.desc()).limit(limit + 1)
        with self._session_factory() as db:
            states = [state for state in db.scalars(stmt).all() if state is not None]
        page = states[:limit]
        return page, (page[-1].last_active, page[-1].session_id) if len(states) > limit else None

    def background_groups(self, *, user: str) -> list[tuple[SessionOwner | None, int]]:
        """Each owner with unarchived background sessions (None: the chats without owner) and how many it has,
        by the latest background activity, newest first."""
        stmt = (
            select(SessionRow.owner_kind, SessionRow.owner_id, func.count())
            .where(_background_of(user))
            .group_by(SessionRow.owner_kind, SessionRow.owner_id)
            .order_by(func.max(SessionRow.last_active).desc())
        )
        with self._session_factory() as db:
            return [(_owner_from_columns(kind, owner_id), count) for kind, owner_id, count in db.execute(stmt).all()]

    def background_owners(self, *, user: str, session_ids: Iterable[str]) -> list[SessionOwner | None]:
        """The owners of those of *session_ids* that are the user's unarchived background sessions."""
        stmt = select(SessionRow.owner_kind, SessionRow.owner_id).where(
            _background_of(user), SessionRow.session_id.in_(list(session_ids))
        )
        with self._session_factory() as db:
            return [_owner_from_columns(kind, owner_id) for kind, owner_id in db.execute(stmt).all()]

    def failed_background_owners(self, *, user: str) -> list[SessionOwner | None]:
        """The owners of the user's unarchived background sessions whose latest turn failed unseen."""
        stmt = (
            _failed_rows(_background_of(user)).with_only_columns(SessionRow.owner_kind, SessionRow.owner_id).distinct()
        )
        with self._session_factory() as db:
            return [_owner_from_columns(kind, owner_id) for kind, owner_id in db.execute(stmt).all()]

    def search_sessions(self, *, user: str, query: str, fulltext: bool, limit: int) -> list[SessionSearchMatch]:
        """The user's sessions (active and archived) whose title, or with *fulltext* a chat message, contains *query*.

        Case-insensitive substring match, most recently active first. Fulltext matches only what the
        user and the agent said, never tool calls or tool output. A fulltext match
        carries a snippet around the first matching message.
        """
        # ponytail: naive LIKE scan over every message event of the user's sessions, no FTS index.
        # Fine up to roughly 10k sessions / a few 100k events per user; beyond that, add a Postgres
        # tsvector (GIN) index and an SQLite fts5 table over message text and query those instead.
        matches = SessionRow.title.icontains(query, autoescape=True)
        if fulltext:
            message_hit = exists().where(SessionEventRow.session_id == SessionRow.session_id, _message_contains(query))
            matches = or_(matches, message_hit)
        stmt = (
            select(SessionRow.state)
            .where(SessionRow.user == user, matches)
            .order_by(SessionRow.last_active.desc(), SessionRow.session_id)
            .limit(limit)
        )
        with self._session_factory() as db:
            states = [state for state in db.scalars(stmt).all() if state is not None]
            snippets = self._first_message_snippets(db, [s.session_id for s in states], query) if fulltext else {}
        return [SessionSearchMatch(state=state, snippet=snippets.get(state.session_id)) for state in states]

    def _first_message_snippets(self, db: Any, session_ids: list[str], query: str) -> dict[str, str]:
        first_seq = (
            select(SessionEventRow.session_id, func.min(SessionEventRow.seq).label("seq"))
            .where(SessionEventRow.session_id.in_(session_ids), _message_contains(query))
            .group_by(SessionEventRow.session_id)
            .subquery()
        )
        stmt = select(SessionEventRow.session_id, _event_content()).join(
            first_seq,
            and_(SessionEventRow.session_id == first_seq.c.session_id, SessionEventRow.seq == first_seq.c.seq),
        )
        snippets: dict[str, str] = {}
        for session_id, content in db.execute(stmt).all():
            snippet = _snippet_around(content, query)
            if snippet is not None:
                snippets[session_id] = snippet
        return snippets

    def owned_sessions(self, owner: SessionOwner) -> list[str]:
        """The sessions *owner* owns, newest first."""
        stmt = select(SessionRow.session_id).where(_owned_by(owner)).order_by(SessionRow.last_active.desc())
        with self._session_factory() as db:
            return list(db.scalars(stmt).all())

    def delete_session(self, session_id: str) -> bool:
        with self._session_factory.begin() as db:
            row = db.get(SessionRow, session_id)
            deleted = row is not None
            if row is not None:
                db.delete(row)  # FK cascade drops history/events/usage/llm/audit/token rows
        session_dir = self.sessions_dir / session_id
        if session_dir.exists():
            deleted = True
            try:
                shutil.rmtree(session_dir)
            except OSError as exc:
                # The DB row (source of truth) is already gone; a failed workspace
                # removal only leaves orphan files, which the sandbox orphan cleanup
                # sweeps. Don't fail the delete over it.
                logger.warning(f"Failed to remove workspace dir for session {session_id}: {exc}")
        if deleted:
            self._notify_change()
        return deleted

    def save_state(self, state: SessionState) -> None:
        self._save_state(state)

    def _save_state(self, state: SessionState) -> None:
        (self.sessions_dir / state.session_id).mkdir(parents=True, exist_ok=True)
        with self._session_factory.begin() as db:
            row = db.get(SessionRow, state.session_id)
            columns = _state_columns(state)
            if row is None:
                # Owner is set separately via save_meta (fork saves state first).
                db.add(SessionRow(session_id=state.session_id, user="", **columns))
            else:
                for key, value in columns.items():
                    setattr(row, key, value)
        self._notify_change()

    # --- Read tracking ---

    def record_reply(self, session_id: str, *, read: bool) -> None:
        """The agent replied just now; *read* when the user watched the reply land."""
        now = datetime.now(tz=UTC)
        values = {"last_reply_at": now, "last_read_at": now} if read else {"last_reply_at": now}
        with self._session_factory.begin() as db:
            db.execute(update(SessionRow).where(SessionRow.session_id == session_id).values(**values))

    def mark_read(self, session_id: str) -> bool:
        """Mark the session's latest reply read; ``False`` (and nothing written) when it already was."""
        with self._session_factory.begin() as db:
            result = db.execute(
                update(SessionRow)
                .where(SessionRow.session_id == session_id, _unread())
                .values(last_read_at=datetime.now(tz=UTC))
            )
        return affected_rows(result) > 0

    def failed_sessions(self, session_ids: Iterable[str]) -> set[str]:
        """Sessions whose latest turn failed and that the user has not looked at since.

        Derived from what is stored anyway: the root span of every finished turn keeps how it ended, and
        reading the session moves ``last_read_at`` past the reply that every turn ends in. A user who
        cancels a turn interrupted it; only an error counts.
        """
        stmt = _failed_rows(SessionRow.session_id.in_(list(session_ids)))
        with self._session_factory() as db:
            return set(db.scalars(stmt).all())

    def session_titles(self, session_ids: Iterable[str]) -> dict[str, str]:
        """The titles of *session_ids* in one query; a session without a title has none."""
        stmt = select(SessionRow.session_id, SessionRow.title).where(SessionRow.session_id.in_(list(session_ids)))
        with self._session_factory() as db:
            return {session_id: title for session_id, title in db.execute(stmt) if title is not None}

    def unread_sessions(self, session_ids: Iterable[str]) -> set[str]:
        stmt = select(SessionRow.session_id).where(SessionRow.session_id.in_(list(session_ids)), _unread())
        with self._session_factory() as db:
            return set(db.scalars(stmt).all())

    def _notify_change(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def load_history(self, session_id: str) -> list[ModelMessage]:
        """The agent's model history, with the requests pydantic-ai merged on a run split apart again.

        Fold detection and turn boundaries (compaction, rewind, fork) need a fold, an output-tool return
        and the next prompt as separate requests. The next run merges them again before sending.
        """
        with self._session_factory() as db:
            row = db.get(SessionHistoryRow, session_id)
            return split_merged_requests(list(row.messages)) if row is not None else []

    def save_history(self, session_id: str, messages: list[ModelMessage]) -> None:
        with self._session_factory.begin() as db:
            row = db.get(SessionHistoryRow, session_id)
            if row is None:
                db.add(SessionHistoryRow(session_id=session_id, messages=messages))
            else:
                row.messages = messages
        self._notify_change()

    # --- Usage tracking persistence ---

    def load_usage(self, session_id: str) -> UsageTracker:
        with self._session_factory() as db:
            row = db.get(SessionUsageRow, session_id)
            return row.tracker if row is not None else UsageTracker()

    def save_usage(self, session_id: str, tracker: UsageTracker) -> None:
        with self._session_factory.begin() as db:
            row = db.get(SessionUsageRow, session_id)
            if row is None:
                db.add(SessionUsageRow(session_id=session_id, tracker=tracker))
            else:
                row.tracker = tracker

    # --- Per-LLM-request log (API tokens + input-shape ratios) ---

    def load_llm_request_log(self, session_id: str) -> LlmRequestLog:
        with self._session_factory() as db:
            row = db.get(SessionLlmRequestRow, session_id)
            return row.log if row is not None else LlmRequestLog()

    def load_llm_request_logs(self, session_ids: Iterable[str]) -> dict[str, LlmRequestLog]:
        """The logs of *session_ids* in one query; a session without requests has none."""
        with self._session_factory() as db:
            rows = db.scalars(
                select(SessionLlmRequestRow).where(SessionLlmRequestRow.session_id.in_(list(session_ids)))
            )
            return {row.session_id: row.log for row in rows}

    def save_llm_request_log(self, session_id: str, log: LlmRequestLog) -> None:
        with self._session_factory.begin() as db:
            row = db.get(SessionLlmRequestRow, session_id)
            if row is None:
                db.add(SessionLlmRequestRow(session_id=session_id, log=log))
            else:
                row.log = log

    # --- Latest LLM context per agent role (debug view) ---

    def load_llm_context(self, session_id: str, role: LlmSource) -> LlmContext | None:
        with self._session_factory() as db:
            row = db.get(SessionLlmContextRow, (session_id, role))
            return row.context if row is not None else None

    def save_llm_context(self, session_id: str, context: LlmContext) -> None:
        with self._session_factory.begin() as db:
            db.merge(SessionLlmContextRow(session_id=session_id, role=context.role, context=context))

    # --- Timing spans of finished turns ---

    def save_turn_spans(self, session_id: str, turn_id: str, spans: list[Span]) -> None:
        with self._session_factory.begin() as db:
            db.add_all(SessionSpanRow(session_id=session_id, turn_id=turn_id, **span.model_dump()) for span in spans)

    def load_turn_spans(self, session_id: str, turn_id: str) -> list[Span]:
        stmt = (
            select(SessionSpanRow)
            .where(SessionSpanRow.session_id == session_id, SessionSpanRow.turn_id == turn_id)
            .order_by(SessionSpanRow.started_at)
        )
        with self._session_factory() as db:
            return [_span_from_row(row) for row in db.scalars(stmt)]

    def load_turn_roots(self, session_id: str) -> dict[str, Span]:
        """The root ``turn`` span of every finished turn by turn id, oldest first."""
        stmt = (
            select(SessionSpanRow)
            .where(SessionSpanRow.session_id == session_id, SessionSpanRow.parent_id.is_(None))
            .order_by(SessionSpanRow.started_at)
        )
        with self._session_factory() as db:
            return {row.turn_id: _span_from_row(row) for row in db.scalars(stmt)}

    # --- Message queue ---
    # Recall, flush and hand-over each take rows out in one transaction: whoever takes a row first has it.

    def enqueue(self, session_id: str, message: TurnMessage) -> QueuedMessage:
        """Put *message* at the end of the session's queue."""
        with self._session_factory.begin() as db:
            last = db.scalar(select(func.max(SessionQueueRow.position)).where(SessionQueueRow.session_id == session_id))
            row = SessionQueueRow(
                id=secrets.token_hex(8),
                session_id=session_id,
                position=(last or 0) + 1,
                message=message.model_dump(mode="json"),
                send_now=False,
                created_at=datetime.now(tz=UTC),
            )
            db.add(row)
            return _queued_message(row)

    def load_queue(self, session_id: str) -> list[QueuedMessage]:
        with self._session_factory() as db:
            return [_queued_message(row) for row in db.scalars(_queue_rows(session_id))]

    def take_queued(self, session_id: str, message_id: str) -> QueuedMessage | None:
        """Take one message out of the queue; None when it is no longer there."""
        with self._session_factory.begin() as db:
            row = db.get(SessionQueueRow, message_id)
            if row is None or row.session_id != session_id:
                return None
            db.delete(row)
            return _queued_message(row)

    def take_queue(self, session_id: str) -> list[QueuedMessage]:
        """Take the whole queue out, in order."""
        return self._take_rows(_queue_rows(session_id))

    def mark_send_now(self, session_id: str, message_id: str) -> bool:
        """Mark a queued message to be handed to the running turn; False when it is no longer queued."""
        with self._session_factory.begin() as db:
            result = db.execute(
                update(SessionQueueRow)
                .where(SessionQueueRow.id == message_id, SessionQueueRow.session_id == session_id)
                .values(send_now=True)
            )
            return affected_rows(result) > 0

    def clear_send_now(self, session_id: str) -> bool:
        """Unmark the session's queued messages; whether any was marked."""
        return self._unmark(SessionQueueRow.session_id == session_id)

    def clear_all_send_now(self) -> None:
        """Unmark every queued message, for a start-up: the turns they were meant for ended with the old process."""
        self._unmark()

    def _unmark(self, *where: ColumnElement[bool]) -> bool:
        with self._session_factory.begin() as db:
            result = db.execute(update(SessionQueueRow).where(SessionQueueRow.send_now, *where).values(send_now=False))
            return affected_rows(result) > 0

    def take_send_now(self, session_id: str) -> list[QueuedMessage]:
        """Take the messages marked "send now" out, in order: they overtake the unmarked ones."""
        return self._take_rows(_queue_rows(session_id).where(SessionQueueRow.send_now))

    def _take_rows(self, stmt: Select[SessionQueueRow]) -> list[QueuedMessage]:
        with self._session_factory.begin() as db:
            rows = list(db.scalars(stmt))
            for row in rows:
                db.delete(row)
            return [_queued_message(row) for row in rows]

    # --- Compaction summary tree ---

    def load_compaction(self, session_id: str) -> SessionCompaction:
        with self._session_factory() as db:
            row = db.get(SessionCompactionRow, session_id)
            return row.tree if row is not None else SessionCompaction()

    def save_compaction(self, session_id: str, tree: SessionCompaction) -> None:
        with self._session_factory.begin() as db:
            row = db.get(SessionCompactionRow, session_id)
            if row is None:
                db.add(SessionCompactionRow(session_id=session_id, tree=tree))
            else:
                row.tree = tree
        self._notify_change()

    # --- In-flight LLM request activity (transient — stays on disk) ---

    def load_llm_request_state(self, session_id: str) -> LlmRequestState | None:
        path = self.sessions_dir / session_id / "llm_activity.yaml"
        if not path.exists():
            return None
        with open(path) as f:
            raw = yaml.safe_load(f)
        if not raw:
            return None
        return LlmRequestState.model_validate(raw)

    def save_llm_request_state(self, session_id: str, state: LlmRequestState) -> None:
        session_dir = self.sessions_dir / session_id
        session_dir.mkdir(parents=True, exist_ok=True)
        path = session_dir / "llm_activity.yaml"
        with open(path, "w") as f:
            yaml.dump(state.model_dump(mode="json"), f, default_flow_style=False, allow_unicode=True, sort_keys=False)

    def clear_llm_request_state(self, session_id: str) -> None:
        path = self.sessions_dir / session_id / "llm_activity.yaml"
        path.unlink(missing_ok=True)

    # --- Sandbox snapshot persistence (column on the session row) ---

    def load_sandbox_snapshot(self, session_id: str) -> SessionSandboxSnapshot | None:
        with self._session_factory() as db:
            row = db.get(SessionRow, session_id)
            return row.sandbox_snapshot if row is not None else None

    def save_sandbox_snapshot(self, session_id: str, snapshot: SessionSandboxSnapshot) -> None:
        with self._session_factory.begin() as db:
            row = db.get(SessionRow, session_id)
            if row is None:
                raise FileNotFoundError(f"Session {session_id} not found")
            row.sandbox_snapshot = snapshot
        self._notify_change()

    def clear_sandbox_snapshot(self, session_id: str) -> None:
        with self._session_factory.begin() as db:
            row = db.get(SessionRow, session_id)
            if row is not None:
                row.sandbox_snapshot = None
        self._notify_change()

    # --- Event log (ordered display history) ---
    #
    # Single-process assumption: all event writes are serialized by the in-process
    # ``_events_lock``. ``append_events`` allocates seq via ``MAX(seq)+1`` and
    # ``_rewrite_events`` does delete-all + reinsert; neither is safe across
    # processes. The deployment runs a single uvicorn process (chart replicas: 1,
    # no workers), so this holds. If we ever scale past one process/replica sharing
    # the DB, this breaks: add a UniqueConstraint(session_id, seq) + insert-on-
    # conflict retry, and replace the rewrite with a targeted update.

    def _load_events_unlocked(self, session_id: str) -> list[dict[str, Any]]:
        with self._session_factory() as db:
            rows = db.scalars(
                select(SessionEventRow).where(SessionEventRow.session_id == session_id).order_by(SessionEventRow.seq)
            ).all()
        return [dict(row.data) for row in rows]

    def load_events(self, session_id: str) -> list[dict[str, Any]]:
        with self._events_lock:
            return self._load_events_unlocked(session_id)

    def _next_seq(self, db: Any, session_id: str) -> int:
        current = db.scalar(select(func.max(SessionEventRow.seq)).where(SessionEventRow.session_id == session_id))
        return (current + 1) if current is not None else 0

    def _event_row(self, session_id: str, seq: int, event: dict[str, Any]) -> SessionEventRow:
        data = _to_json_safe(event)
        return SessionEventRow(
            session_id=session_id,
            seq=seq,
            timestamp=_parse_timestamp(data.get("timestamp")),
            data=data,
        )

    def append_events(self, session_id: str, events: list[dict[str, Any]]) -> int:
        """Append *events* and return the index of the first of them."""
        ts = datetime.now(tz=UTC)
        with self._events_lock, self._session_factory.begin() as db:
            first = seq = self._next_seq(db, session_id)
            for event in events:
                db.add(self._event_row(session_id, seq, _timestamped_event(event, now=ts)))
                seq += 1
        self._notify_change()
        return first

    def _rewrite_events(self, session_id: str, events: list[dict[str, Any]]) -> None:
        with self._session_factory.begin() as db:
            db.execute(delete(SessionEventRow).where(SessionEventRow.session_id == session_id))
            for seq, event in enumerate(events):
                db.add(self._event_row(session_id, seq, event))

    def save_events(self, session_id: str, events: list[dict[str, Any]]) -> None:
        with self._events_lock:
            self._rewrite_events(session_id, events)
        self._notify_change()

    def update_events(
        self,
        session_id: str,
        updater: Callable[[list[dict[str, Any]]], Any],
    ) -> Any:
        with self._events_lock:
            events = self._load_events_unlocked(session_id)
            original_ids = {id(event) for event in events}
            result = updater(events)
            new_event_indexes = [index for index, event in enumerate(events) if id(event) not in original_ids]
            if new_event_indexes:
                ts = datetime.now(tz=UTC)
                for index in new_event_indexes:
                    events[index] = _timestamped_event(events[index], now=ts)
            self._rewrite_events(session_id, events)
            self._notify_change()
            return result

    def session_ids_with_open_approval_requests(self) -> list[str]:
        """Sessions that have more approval requests than responses in their event log.

        A cheap SQL prefilter so callers don't load every session's events; they still pair
        requests with responses on the loaded events to find the open ones.
        """
        role = SessionEventRow.data["role"].as_string()
        decided = SessionEventRow.data["decision"].as_string().is_not(None)
        escalation = role.in_(ESCALATION_RESPONSE_FIELDS)
        is_request = or_(role == TOOL_APPROVAL_REQUEST_ROLE, and_(escalation, ~decided))
        is_response = or_(role == TOOL_APPROVAL_RESPONSE_ROLE, and_(escalation, decided))
        stmt = (
            select(SessionEventRow.session_id)
            .where(or_(role.in_([TOOL_APPROVAL_REQUEST_ROLE, TOOL_APPROVAL_RESPONSE_ROLE]), escalation))
            .group_by(SessionEventRow.session_id)
            .having(func.sum(case((is_request, 1), else_=0)) > func.sum(case((is_response, 1), else_=0)))
        )
        with self._session_factory() as db:
            return list(db.scalars(stmt).all())

    def session_ids_with_cut_off_turn(self) -> list[str]:
        """Sessions whose last turn has no end in the event log: the last event that starts or ends a turn
        (see ``transcript.is_turn_terminal_event``) is a user message.

        Reads each session's log from its end, so it does not get slower with the length of the logs.
        """
        role = SessionEventRow.data["role"].as_string()
        partial = SessionEventRow.data["partial"].as_boolean()
        last_role = (
            select(role)
            .where(
                SessionEventRow.session_id == SessionRow.session_id,
                or_(role.in_(["user", "error"]), and_(role == "assistant", partial.is_not(True))),
            )
            .order_by(SessionEventRow.seq.desc())
            .limit(1)
            .correlate(SessionRow)
            .scalar_subquery()
        )
        with self._session_factory() as db:
            return list(db.scalars(select(SessionRow.session_id).where(last_role == "user")))

    def save_cut_off_turn(
        self,
        session_id: str,
        *,
        events: list[dict[str, Any]],
        history: list[ModelMessage],
        turn_id: str | None,
        root_span: Span,
        replied_at: datetime | None,
    ) -> None:
        """Write what closes a cut-off turn at once: a server that dies in between must not find half of it.

        Without *replied_at* the session's read tracking stays as it is; without *turn_id* (events from before
        turns had one) there is no span to write.
        """
        with self._events_lock, self._session_factory.begin() as db:
            db.execute(delete(SessionEventRow).where(SessionEventRow.session_id == session_id))
            db.add_all(self._event_row(session_id, seq, event) for seq, event in enumerate(events))
            db.merge(SessionHistoryRow(session_id=session_id, messages=history))
            if turn_id is not None:
                db.add(SessionSpanRow(session_id=session_id, turn_id=turn_id, **root_span.model_dump()))
            if replied_at is not None:
                db.execute(
                    update(SessionRow).where(SessionRow.session_id == session_id).values(last_reply_at=replied_at)
                )
        self._notify_change()

    # --- Audit log (append-only) ---

    def append_audit(self, session_id: str, entry: dict[str, Any]) -> None:
        data = _to_json_safe(entry)
        with self._session_factory.begin() as db:
            db.add(
                SessionAuditRow(
                    session_id=session_id,
                    timestamp=_parse_timestamp(data.get("timestamp")),
                    data=data,
                )
            )

    def load_audit(self, session_id: str) -> list[dict[str, Any]]:
        with self._session_factory() as db:
            rows = db.scalars(
                select(SessionAuditRow).where(SessionAuditRow.session_id == session_id).order_by(SessionAuditRow.id)
            ).all()
        return [dict(row.data) for row in rows]

    # --- Sandbox token persistence ---

    def get_sandbox_token(self, session_id: str) -> str | None:
        with self._session_factory() as db:
            row = db.get(SandboxTokenRow, session_id)
            return row.token if row is not None else None

    def session_id_for_sandbox_token(self, token: str) -> str | None:
        with self._session_factory() as db:
            row = db.scalars(select(SandboxTokenRow).where(SandboxTokenRow.token == token)).first()
            return row.session_id if row is not None else None

    def put_sandbox_token(self, session_id: str, token: str) -> None:
        with self._session_factory.begin() as db:
            row = db.get(SandboxTokenRow, session_id)
            if row is None:
                db.add(SandboxTokenRow(session_id=session_id, token=token))
            else:
                row.token = token

"""delete the persisted slash commands: each command's user line and its result event

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-05 12:00:00.000000

The server no longer has slash commands, so no reader should have to recognize their events. An event's
position is its index (`seq` runs from 0 without gaps), so the events after a deleted one move up, and
what stores an index moves with them: a fork's `forked_from.event_count` and the facts' `source_seqs`,
both in the current extraction (the source) and in `memory_facts` (its projection). Memory extractions
keep their `input_hash`; the rendered input of an affected session changes with the indexes, so the
memory spawner extracts it once more.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

_events = sa.table(
    "session_events",
    sa.column("id", sa.BigInteger),
    sa.column("session_id", sa.String),
    sa.column("seq", sa.Integer),
    sa.column("data", _JSON),
)
_sessions = sa.table("sessions", sa.column("session_id", sa.String), sa.column("state", _JSON))
_extractions = sa.table(
    "memory_session_extractions",
    sa.column("id", sa.BigInteger),
    sa.column("session_id", sa.String),
    sa.column("is_current", sa.Boolean),
    sa.column("extraction", _JSON),
)
_facts = sa.table(
    "memory_facts", sa.column("id", sa.BigInteger), sa.column("session_id", sa.String), sa.column("source_seqs", _JSON)
)


def slash_event_indexes(events: list[dict[str, Any]]) -> set[int]:
    """The command result events, and the user line each one answered (the event right before it)."""
    results = {index for index, event in enumerate(events) if event.get("role") == "command"}
    lines = {
        index - 1
        for index in results
        if index > 0
        and events[index - 1].get("role") == "user"
        and str(events[index - 1].get("content", "")).startswith("/")
    }
    return results | lines


def moved(index: int, dropped: set[int]) -> int:
    """Where the event at *index* (or the count *index*) lands once the *dropped* events are gone."""
    return index - sum(1 for d in dropped if d < index)


def remapped_seqs(source_seqs: list[int], dropped: set[int]) -> list[int]:
    return [moved(seq, dropped) for seq in source_seqs if seq not in dropped]


def upgrade() -> None:
    bind = op.get_bind()
    affected = bind.scalars(
        sa.select(_events.c.session_id).where(_events.c.data["role"].as_string() == "command").distinct()
    ).all()
    for session_id in affected:
        _drop_slash_events(bind, session_id)


def _drop_slash_events(bind: sa.Connection, session_id: str) -> None:
    rows = bind.execute(
        sa.select(_events.c.id, _events.c.seq, _events.c.data)
        .where(_events.c.session_id == session_id)
        .order_by(_events.c.seq)
    ).all()
    if [row.seq for row in rows] != list(range(len(rows))):
        raise RuntimeError(f"Session {session_id}: event seqs are not contiguous from 0, positions are ambiguous")
    dropped = slash_event_indexes([row.data for row in rows])

    bind.execute(sa.delete(_events).where(_events.c.id.in_([rows[index].id for index in dropped])))
    for row in rows:
        if row.seq not in dropped and (seq := moved(row.seq, dropped)) != row.seq:
            bind.execute(sa.update(_events).where(_events.c.id == row.id).values(seq=seq))

    for fact_id, source_seqs in bind.execute(
        sa.select(_facts.c.id, _facts.c.source_seqs).where(_facts.c.session_id == session_id)
    ).all():
        if (remapped := remapped_seqs(source_seqs, dropped)) != source_seqs:
            bind.execute(sa.update(_facts).where(_facts.c.id == fact_id).values(source_seqs=remapped))

    for extraction_id, extraction in bind.execute(
        sa.select(_extractions.c.id, _extractions.c.extraction).where(
            _extractions.c.session_id == session_id, _extractions.c.is_current
        )
    ).all():
        facts = [fact | {"source_seqs": remapped_seqs(fact["source_seqs"], dropped)} for fact in extraction["facts"]]
        if facts != extraction["facts"]:
            bind.execute(
                sa.update(_extractions)
                .where(_extractions.c.id == extraction_id)
                .values(extraction=extraction | {"facts": facts})
            )

    state = bind.scalar(sa.select(_sessions.c.state).where(_sessions.c.session_id == session_id))
    fork = (state or {}).get("forked_from")
    if fork is not None and (count := moved(fork["event_count"], dropped)) != fork["event_count"]:
        bind.execute(
            sa.update(_sessions)
            .where(_sessions.c.session_id == session_id)
            .values(state=state | {"forked_from": fork | {"event_count": count}})
        )


def downgrade() -> None:
    # The deleted events are gone; the schema is unchanged, so there is nothing to undo.
    pass

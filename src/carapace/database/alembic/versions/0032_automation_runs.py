"""the run history of automations

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-07 10:00:00.000000

One row per run. Earlier runs come from the user events that carry a `trigger` (since #834), where the turn's end
can be told: a turn without its final answer or error records no run. Runs of automations deleted since are left
out, and so are runs before #834, whose events have no trigger.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

import carapace.database.base

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
_DATETIME = carapace.database.base.UtcDateTime(timezone=True)
# The terminal error of a turn the user stopped (TURN_INTERRUPTED_MESSAGE); every other error ended a failed turn.
_INTERRUPTED = "The previous turn was interrupted before completion."

_events = sa.table(
    "session_events",
    sa.column("session_id", sa.String),
    sa.column("seq", sa.Integer),
    sa.column("timestamp", _DATETIME),
    sa.column("data", _JSON),
)
_automations = sa.table("automations", sa.column("id", sa.String))
_runs = sa.table(
    "automation_runs",
    sa.column("id", sa.String),
    sa.column("automation_id", sa.String),
    sa.column("session_id", sa.String),
    sa.column("trigger_kind", sa.String),
    sa.column("triggered_at", _DATETIME),
    sa.column("outcome", sa.String),
    sa.column("turn_id", sa.String),
    sa.column("turn_messages", sa.Integer),
    sa.column("started_at", _DATETIME),
    sa.column("ended_at", _DATETIME),
)


def upgrade() -> None:
    op.create_table(
        "automation_runs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("automation_id", sa.String(length=256), nullable=False),
        sa.Column("session_id", sa.String(length=256), nullable=False),
        sa.Column("trigger_kind", sa.String(length=16), nullable=False),
        sa.Column("triggered_at", _DATETIME, nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("turn_id", sa.String(length=32), nullable=True),
        sa.Column("turn_messages", sa.Integer(), nullable=True),
        sa.Column("started_at", _DATETIME, nullable=True),
        sa.Column("ended_at", _DATETIME, nullable=True),
        sa.ForeignKeyConstraint(["automation_id"], ["automations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_automation_runs_automation_triggered", "automation_runs", ["automation_id", "triggered_at"])
    op.create_index("ix_automation_runs_session_turn", "automation_runs", ["session_id", "turn_id"])

    bind = op.get_bind()
    automation_ids = set(bind.scalars(sa.select(_automations.c.id)))
    events = bind.execute(
        sa.select(_events.c.session_id, _events.c.timestamp, _events.c.data).order_by(
            _events.c.session_id, _events.c.seq
        )
    )
    rows = [run for run in past_runs(events) if run["automation_id"] in automation_ids]
    if rows:
        op.bulk_insert(_runs, rows)


def downgrade() -> None:
    """Drops the run history; the events it was partly made from stay."""
    op.drop_index("ix_automation_runs_session_turn", table_name="automation_runs")
    op.drop_index("ix_automation_runs_automation_triggered", table_name="automation_runs")
    op.drop_table("automation_runs")


class _Turn:
    # No dataclass: Alembic loads revisions outside sys.modules, where dataclasses cannot resolve them.
    def __init__(self, turn_id: str | None) -> None:
        self.turn_id = turn_id
        # Each run's trigger with its own user event's time: where the turn took it, at its start or by send now.
        self.triggers: list[tuple[dict[str, Any], datetime | None]] = []
        self.messages = 0


def past_runs(events: Iterable[tuple[str, datetime | None, dict[str, Any]]]) -> list[dict[str, Any]]:
    """The runs that *events* (ordered by session, then position) record, one per user event with a trigger whose
    turn ended. A user event starts a turn unless it carries the open turn's id, as in session/transcript.py."""
    runs: list[dict[str, Any]] = []
    session: str | None = None
    turn: _Turn | None = None
    for session_id, timestamp, event in events:
        if session_id != session:
            session, turn = session_id, None
        role = event.get("role")
        if role == "user" and isinstance(event.get("content"), str):
            turn_id = event.get("turn_id")
            if turn is None or turn_id is None or turn_id != turn.turn_id:
                turn = _Turn(turn_id=turn_id)
            turn.messages += 1
            if "trigger" in event:
                turn.triggers.append((event["trigger"], timestamp))
        elif turn is not None and (role == "error" or (role == "assistant" and not event.get("partial"))):
            runs += [
                _run(session_id, turn, trigger, _outcome(event), started_at=started_at, ended_at=timestamp)
                for trigger, started_at in turn.triggers
            ]
            turn = None
    return runs


def _outcome(terminal: dict[str, Any]) -> str:
    if terminal["role"] == "assistant":
        # A task_failed verdict: the agent's final answer with a warning.
        return "failed" if terminal.get("final_status") == "warning" else "ok"
    return "cancelled" if terminal.get("content") == _INTERRUPTED else "failed"


def _run(
    session_id: str,
    turn: _Turn,
    trigger: dict[str, Any],
    outcome: str,
    *,
    started_at: datetime | None,
    ended_at: datetime | None,
) -> dict[str, Any]:
    return {
        "id": secrets.token_hex(8),
        "automation_id": trigger["automation_id"],
        "session_id": session_id,
        "trigger_kind": trigger["kind"],
        "triggered_at": datetime.fromisoformat(trigger["triggered_at"]),
        "outcome": outcome,
        "turn_id": turn.turn_id,
        "turn_messages": turn.messages,
        "started_at": started_at,
        "ended_at": ended_at,
    }

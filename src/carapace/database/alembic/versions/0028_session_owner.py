"""sessions have an owner (an automation) instead of an automation reference

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-06 18:00:00.000000

An automation owns the sessions its runs created and its persistent session. Sessions of automations that no
longer exist get no owner; their origin stays `automation`. Two automations claiming one session (as a run's
session or as their persistent session) stop the migration: which one keeps it is the user's call.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
_OLD_CHECK = "ck_sessions_automation_id_for_automation_origin"
_CHECK = "ck_sessions_owner_complete"

_sessions = sa.table(
    "sessions",
    sa.column("session_id", sa.String),
    sa.column("user", sa.String),
    sa.column("origin", sa.String),
    sa.column("automation_id", sa.String),
    sa.column("owner_kind", sa.String),
    sa.column("owner_id", sa.String),
    sa.column("state", _JSON),
)
_automations = sa.table("automations", sa.column("id", sa.String), sa.column("data", _JSON))


def upgrade() -> None:
    with op.batch_alter_table("sessions") as batch_op:
        batch_op.add_column(sa.Column("owner_kind", sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column("owner_id", sa.String(length=256), nullable=True))

    bind = op.get_bind()
    sessions = bind.execute(
        sa.select(_sessions.c.session_id, _sessions.c.user, _sessions.c.automation_id, _sessions.c.state)
    ).all()
    owners = session_owners(
        sessions={session_id: (user, automation_id) for session_id, user, automation_id, _ in sessions},
        automations=dict(bind.execute(sa.select(_automations.c.id, _automations.c.data)).all()),
    )
    for session_id, _, _, state in sessions:
        owner_id = owners.get(session_id)
        owner = {"kind": "automation", "id": owner_id} if owner_id is not None else None
        values: dict[str, Any] = {"owner_kind": "automation" if owner_id is not None else None, "owner_id": owner_id}
        if state is not None:
            values["state"] = {key: value for key, value in state.items() if key != "automation_id"} | {"owner": owner}
        bind.execute(_sessions.update().where(_sessions.c.session_id == session_id).values(**values))

    with op.batch_alter_table("sessions") as batch_op:
        batch_op.drop_constraint(_OLD_CHECK, type_="check")
        batch_op.drop_index("ix_sessions_automation_id")
        batch_op.drop_column("automation_id")
        batch_op.create_index("ix_sessions_owner", ["owner_kind", "owner_id"])
        batch_op.create_check_constraint(_CHECK, "(owner_kind IS NULL) = (owner_id IS NULL)")


def session_owners(
    *, sessions: dict[str, tuple[str, str | None]], automations: dict[str, dict[str, Any]]
) -> dict[str, str]:
    """The owning automation per session, from *sessions* (session id: its user and the automation its run was for)
    and the automation definitions (automation id: definition). A persistent session of another user is not claimed:
    saving never checked it, and it must not show that user a foreign automation. Fails naming the automations that
    claim one session."""
    claims: defaultdict[str, set[str]] = defaultdict(set)
    for session_id, (_, automation_id) in sessions.items():
        if automation_id in automations:
            claims[session_id].add(automation_id)
    for automation_id, definition in automations.items():
        session_id = definition.get("persistent_session_id")
        if session_id in sessions and sessions[session_id][0] == definition["user"]:
            claims[session_id].add(automation_id)
    shared = {session_id: sorted(ids) for session_id, ids in claims.items() if len(ids) > 1}
    if shared:

        def named(ids: list[str]) -> str:
            return ", ".join(f"{automation_id} ({automations[automation_id]['name']})" for automation_id in ids)

        listed = "; ".join(f"{session_id}: {named(ids)}" for session_id, ids in sorted(shared.items()))
        raise RuntimeError(f"Sessions claimed by more than one automation, resolve by hand: {listed}")
    return {session_id: ids.pop() for session_id, ids in claims.items()}


def downgrade() -> None:
    """An automation session gets the automation of its latest run back; owners of user sessions are dropped."""
    with op.batch_alter_table("sessions") as batch_op:
        batch_op.add_column(sa.Column("automation_id", sa.String(length=256), nullable=True))

    bind = op.get_bind()
    for session_id, origin, state in bind.execute(
        sa.select(_sessions.c.session_id, _sessions.c.origin, _sessions.c.state)
    ).all():
        automation_id = None
        if origin == "automation":
            run = (state or {}).get("latest_automation_run")
            if run is None:
                raise RuntimeError(f"Automation session {session_id} has no run that names its automation")
            automation_id = run["automation_id"]
        values: dict[str, Any] = {"automation_id": automation_id}
        if state is not None:
            values["state"] = {key: value for key, value in state.items() if key != "owner"} | {
                "automation_id": automation_id
            }
        bind.execute(_sessions.update().where(_sessions.c.session_id == session_id).values(**values))

    with op.batch_alter_table("sessions") as batch_op:
        batch_op.drop_constraint(_CHECK, type_="check")
        batch_op.drop_index("ix_sessions_owner")
        batch_op.drop_column("owner_id")
        batch_op.drop_column("owner_kind")
        batch_op.create_index("ix_sessions_automation_id", ["automation_id"])
        batch_op.create_check_constraint(_OLD_CHECK, "(origin = 'automation') = (automation_id IS NOT NULL)")

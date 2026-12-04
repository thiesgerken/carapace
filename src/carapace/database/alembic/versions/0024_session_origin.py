"""sessions record their origin (user or job) and job id instead of a channel type and ref

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-04 18:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
_CHECK = "ck_sessions_job_id_for_job_origin"
_JOB_REF_PREFIX = "job:"

_old_sessions = sa.table(
    "sessions",
    sa.column("session_id", sa.String),
    sa.column("channel_type", sa.String),
    sa.column("channel_ref", sa.Text),
    sa.column("origin", sa.String),
    sa.column("job_id", sa.String),
    sa.column("state", _JSON),
)


def _origin(channel_type: str, channel_ref: str | None) -> tuple[str, str | None]:
    """Job sessions keep their job; web, CLI and anything else were started by the user."""
    if channel_type != "job":
        return "user", None
    if channel_ref is None or not channel_ref.startswith(_JOB_REF_PREFIX):
        raise RuntimeError(f"Job session with a channel_ref that names no job: {channel_ref!r}")
    return "job", channel_ref.removeprefix(_JOB_REF_PREFIX)


def _state_update(state: dict | None, drop: tuple[str, ...], values: dict[str, str | None]) -> dict[str, dict]:
    """The `state` to write, if the row has one: writing None through sa.JSON would store JSON null, not NULL."""
    if state is None:
        return {}
    return {"state": {key: value for key, value in state.items() if key not in drop} | values}


def upgrade() -> None:
    with op.batch_alter_table("sessions") as batch_op:
        batch_op.add_column(sa.Column("origin", sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column("job_id", sa.String(length=256), nullable=True))

    bind = op.get_bind()
    rows = bind.execute(
        sa.select(
            _old_sessions.c.session_id, _old_sessions.c.channel_type, _old_sessions.c.channel_ref, _old_sessions.c.state
        )
    ).all()
    for session_id, channel_type, channel_ref, state in rows:
        origin, job_id = _origin(channel_type, channel_ref)
        bind.execute(
            _old_sessions.update()
            .where(_old_sessions.c.session_id == session_id)
            .values(
                origin=origin,
                job_id=job_id,
                **_state_update(state, ("channel_type", "channel_ref"), {"origin": origin, "job_id": job_id}),
            )
        )

    with op.batch_alter_table("sessions") as batch_op:
        batch_op.drop_index("ix_sessions_channel")
        batch_op.drop_index("ix_sessions_channel_type")
        batch_op.drop_column("channel_ref")
        batch_op.drop_column("channel_type")
        batch_op.alter_column("origin", existing_type=sa.String(length=16), nullable=False)
        batch_op.create_index("ix_sessions_origin", ["origin"])
        batch_op.create_index("ix_sessions_job_id", ["job_id"])
        batch_op.create_check_constraint(_CHECK, "(origin = 'job') = (job_id IS NOT NULL)")


def downgrade() -> None:
    """User sessions come back as web sessions: whether one was a CLI or Matrix session is gone."""
    with op.batch_alter_table("sessions") as batch_op:
        batch_op.add_column(sa.Column("channel_type", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("channel_ref", sa.Text(), nullable=True))

    bind = op.get_bind()
    rows = bind.execute(
        sa.select(_old_sessions.c.session_id, _old_sessions.c.origin, _old_sessions.c.job_id, _old_sessions.c.state)
    ).all()
    for session_id, origin, job_id, state in rows:
        channel_type = "job" if origin == "job" else "web"
        channel_ref = f"{_JOB_REF_PREFIX}{job_id}" if origin == "job" else None
        bind.execute(
            _old_sessions.update()
            .where(_old_sessions.c.session_id == session_id)
            .values(
                channel_type=channel_type,
                channel_ref=channel_ref,
                **_state_update(
                    state, ("origin", "job_id"), {"channel_type": channel_type, "channel_ref": channel_ref}
                ),
            )
        )

    with op.batch_alter_table("sessions") as batch_op:
        batch_op.drop_constraint(_CHECK, type_="check")
        batch_op.drop_index("ix_sessions_job_id")
        batch_op.drop_index("ix_sessions_origin")
        batch_op.drop_column("job_id")
        batch_op.drop_column("origin")
        batch_op.alter_column("channel_type", existing_type=sa.String(length=64), nullable=False)
        batch_op.create_index("ix_sessions_channel_type", ["channel_type"])
        batch_op.create_index("ix_sessions_channel", ["channel_type", "channel_ref"])

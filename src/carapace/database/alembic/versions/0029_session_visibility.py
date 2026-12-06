"""sessions are in the foreground or the background; every existing session stays in the foreground

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-06 20:00:00.000000

"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
_sessions = sa.table("sessions", sa.column("session_id", sa.String), sa.column("state", _JSON))


def upgrade() -> None:
    with op.batch_alter_table("sessions") as batch_op:
        batch_op.add_column(sa.Column("visibility", sa.String(length=16), nullable=False, server_default="foreground"))
        batch_op.create_index("ix_sessions_visibility", ["visibility"])
    _rewrite_states(lambda state: state | {"visibility": "foreground"})


def downgrade() -> None:
    _rewrite_states(lambda state: {key: value for key, value in state.items() if key != "visibility"})
    with op.batch_alter_table("sessions") as batch_op:
        batch_op.drop_index("ix_sessions_visibility")
        batch_op.drop_column("visibility")


def _rewrite_states(rewrite: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    bind = op.get_bind()
    for session_id, state in bind.execute(
        sa.select(_sessions.c.session_id, _sessions.c.state).where(_sessions.c.state.is_not(None))
    ).all():
        bind.execute(_sessions.update().where(_sessions.c.session_id == session_id).values(state=rewrite(state)))

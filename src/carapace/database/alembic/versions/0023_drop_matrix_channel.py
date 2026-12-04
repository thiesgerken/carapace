"""the Matrix channel is gone: drop its sessions and every user's Matrix settings

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-04 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from loguru import logger
from sqlalchemy.dialects import postgresql

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

_users = sa.table("users", sa.column("username", sa.String), sa.column("config", _JSON))
_sessions = sa.table("sessions", sa.column("session_id", sa.String), sa.column("channel_type", sa.String))


def upgrade() -> None:
    bind = op.get_bind()
    # Like SessionManager.delete_session, the foreign keys' ON DELETE CASCADE takes everything hanging
    # off a session (history, events, usage, audit, action log, sandbox tokens, memory extractions).
    # SQLite only honours it with the pragma on, which the app engine sets on every connection.
    if bind.dialect.name == "sqlite" and not bind.exec_driver_sql("PRAGMA foreign_keys").scalar():
        raise RuntimeError("Dropping Matrix sessions needs PRAGMA foreign_keys=ON; run the migration through the app")
    matrix = _sessions.c.channel_type == "matrix"
    session_ids = bind.scalars(sa.select(_sessions.c.session_id).where(matrix)).all()
    bind.execute(_sessions.delete().where(matrix))

    # UserConfig forbids unknown keys, and Matrix was the only channel under "channels".
    matrix_users = 0
    for username, config in bind.execute(sa.select(_users.c.username, _users.c.config)).all():
        if "channels" in config:
            matrix_users += 1
            remaining = {key: value for key, value in config.items() if key != "channels"}
            bind.execute(_users.update().where(_users.c.username == username).values(config=remaining))

    # Files are out of a migration's reach, so the operator removes them.
    leftovers = [f"$CARAPACE_DATA_DIR/sessions/{session_id}" for session_id in session_ids]
    if matrix_users:
        leftovers.append("$CARAPACE_DATA_DIR/matrix_token.yaml (if present)")
    if leftovers:
        logger.warning(
            "Matrix channel removed. Nothing reads these paths any more, so they are safe to delete: "
            + ", ".join(leftovers)
        )


def downgrade() -> None:
    """Nothing to restore: the older UserConfig defaults its channels, and the dropped sessions are gone."""

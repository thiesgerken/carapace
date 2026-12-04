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


def _delete_with_dependents(bind: sa.Connection, table: str, column: str, values: Sequence[object]) -> None:
    """Delete the rows of *table* whose *column* is in *values*, and what references them, depth first.

    What SessionManager.delete_session leaves to ON DELETE CASCADE: migrations run on SQLite with foreign
    keys off (database/engine.py, migration_connection), so here nothing cascades on its own.
    """
    if not values:
        return
    inspector = sa.inspect(bind)
    for child in inspector.get_table_names():
        for fk in inspector.get_foreign_keys(child):
            if fk["referred_table"] != table:
                continue
            if fk.get("options", {}).get("ondelete", "").upper() != "CASCADE":
                raise RuntimeError(f"{child}.{fk['constrained_columns']} references {table} without ON DELETE CASCADE")
            [child_column], [referred_column] = fk["constrained_columns"], fk["referred_columns"]
            referred = sa.table(table, sa.column(column), sa.column(referred_column))
            keys = (
                values
                if referred_column == column
                else bind.scalars(sa.select(referred.c[referred_column]).where(referred.c[column].in_(values))).all()
            )
            _delete_with_dependents(bind, child, child_column, keys)
    rows = sa.table(table, sa.column(column))
    bind.execute(rows.delete().where(rows.c[column].in_(values)))


def upgrade() -> None:
    bind = op.get_bind()
    session_ids = bind.scalars(sa.select(_sessions.c.session_id).where(_sessions.c.channel_type == "matrix")).all()
    _delete_with_dependents(bind, "sessions", "session_id", session_ids)

    # UserConfig forbids unknown keys, and Matrix was the only channel under "channels". The old model
    # saved it with every config, so only a homeserver or an enabled channel means Matrix was set up.
    matrix_configured = False
    for username, config in bind.execute(sa.select(_users.c.username, _users.c.config)).all():
        if "channels" in config:
            matrix = config["channels"].get("matrix", {})
            matrix_configured = matrix_configured or bool(matrix.get("enabled") or matrix.get("homeserver"))
            remaining = {key: value for key, value in config.items() if key != "channels"}
            bind.execute(_users.update().where(_users.c.username == username).values(config=remaining))

    # Files are out of a migration's reach, so the operator removes them. Archived transcripts in the
    # knowledge repos stay: they are the owners' records, not Matrix state.
    leftovers = [f"$CARAPACE_DATA_DIR/sessions/{session_id}" for session_id in session_ids]
    if matrix_configured:
        leftovers.append("$CARAPACE_DATA_DIR/matrix_token.yaml (if present)")
    if leftovers:
        logger.warning(
            "Matrix channel removed. Nothing reads these paths any more, so they are safe to delete: "
            + ", ".join(leftovers)
            + ". Archives of the dropped sessions in knowledge repos are kept."
        )


def downgrade() -> None:
    """Nothing to restore: the older UserConfig defaults its channels, and the dropped sessions are gone."""

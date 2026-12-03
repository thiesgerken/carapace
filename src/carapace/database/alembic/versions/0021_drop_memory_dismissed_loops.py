"""the home page no longer lists open loops, so nothing dismisses them

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-03 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import carapace.database.base

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("ix_memory_dismissed_loops_session_id", table_name="memory_dismissed_loops")
    op.drop_table("memory_dismissed_loops")


def downgrade() -> None:
    """Recreates the empty table: the dismissals themselves are gone."""
    op.create_table(
        "memory_dismissed_loops",
        sa.Column("user", sa.String(length=256), nullable=False),
        sa.Column("loop_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=256), nullable=False),
        sa.Column("dismissed_at", carapace.database.base.UtcDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user"], ["users.username"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user", "loop_id"),
    )
    op.create_index("ix_memory_dismissed_loops_session_id", "memory_dismissed_loops", ["session_id"])

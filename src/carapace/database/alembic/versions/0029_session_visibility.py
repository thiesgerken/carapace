"""sessions are in the foreground or the background; every existing session stays in the foreground

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-06 20:00:00.000000

The stored states have no `visibility` key; they load as foreground, the model's default.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("sessions") as batch_op:
        batch_op.add_column(sa.Column("visibility", sa.String(length=16), nullable=False, server_default="foreground"))
        batch_op.create_index("ix_sessions_visibility", ["visibility"])


def downgrade() -> None:
    """The visibility in the stored states stays behind; the older model ignores the key."""
    with op.batch_alter_table("sessions") as batch_op:
        batch_op.drop_index("ix_sessions_visibility")
        batch_op.drop_column("visibility")

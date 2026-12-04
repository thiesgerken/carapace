"""sessions remember when the agent last replied and when the user last read them

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-04 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import carapace.database.base

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    timestamp = carapace.database.base.UtcDateTime(timezone=True)
    with op.batch_alter_table("sessions") as batch_op:
        batch_op.add_column(sa.Column("last_reply_at", timestamp, nullable=True))
        batch_op.add_column(sa.Column("last_read_at", timestamp, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("sessions") as batch_op:
        batch_op.drop_column("last_read_at")
        batch_op.drop_column("last_reply_at")

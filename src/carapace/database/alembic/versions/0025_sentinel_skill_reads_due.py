"""the sentinel row remembers whether the next evaluation has to bring back the agent's skill reads

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-05 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("session_sentinel") as batch_op:
        batch_op.add_column(sa.Column("skill_reads_due", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("session_sentinel") as batch_op:
        batch_op.drop_column("skill_reads_due")

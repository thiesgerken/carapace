"""when each user last activated each skill

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-01 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import carapace.database.base

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "skill_usage",
        sa.Column("user", sa.String(length=256), nullable=False),
        sa.Column("skill", sa.String(length=256), nullable=False),
        sa.Column("last_used_at", carapace.database.base.UtcDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user"], ["users.username"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user", "skill"),
    )


def downgrade() -> None:
    op.drop_table("skill_usage")

"""delivered pushes that wait for their clear

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-28

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_notifications",
        sa.Column("session_id", sa.String(length=256), nullable=False),
        sa.Column("notif_id", sa.String(length=256), nullable=False),
        sa.Column("subscription_id", sa.String(length=256), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.session_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["subscription_id"], ["notification_subscriptions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "notif_id", "subscription_id"),
    )


def downgrade() -> None:
    op.drop_table("pending_notifications")

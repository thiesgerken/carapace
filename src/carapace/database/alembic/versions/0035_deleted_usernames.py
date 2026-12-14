"""Reserve usernames whose former owners may still have data.

Revision ID: 0035
Revises: 0034
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table("deleted_usernames", sa.Column("username", sa.String(256), primary_key=True))
    op.execute(
        """
        INSERT INTO deleted_usernames (username)
        SELECT DISTINCT username FROM (
            SELECT "user" AS username FROM sessions
            UNION ALL SELECT "user" FROM automations
            UNION ALL SELECT "user" FROM notification_subscriptions
            UNION ALL SELECT "user" FROM auth_sessions
        ) AS owners
        WHERE NOT EXISTS (SELECT 1 FROM users WHERE users.username = owners.username)
        """
    )


def downgrade() -> None:
    """A downgrade loses reservations, including names with no remaining owner records."""
    op.drop_table("deleted_usernames")

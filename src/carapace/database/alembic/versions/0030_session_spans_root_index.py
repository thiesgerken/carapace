"""index session spans by parent and start, so a session's latest root span is found without its child spans

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-06 23:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_session_spans_session_parent_started", "session_spans", ["session_id", "parent_id", "started_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_session_spans_session_parent_started", table_name="session_spans")

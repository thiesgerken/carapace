"""automations decide whether the sessions they create may push to the knowledge repo

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-07 23:30:00.000000

A definition without `knowledge_push` reads as the new default, no pushes. Every automation that exists already gets
`"knowledge_push": true` written into its definition, so it keeps pushing as before.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
_automations = sa.table("automations", sa.column("id", sa.String), sa.column("data", _JSON))


def upgrade() -> None:
    bind = op.get_bind()
    for automation_id, data in bind.execute(sa.select(_automations.c.id, _automations.c.data)).all():
        if "knowledge_push" in data:
            continue
        bind.execute(
            _automations.update()
            .where(_automations.c.id == automation_id)
            .values(data={**data, "knowledge_push": True})
        )


def downgrade() -> None:
    """Nothing to undo: the code before this revision ignores the field."""

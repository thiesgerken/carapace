"""automations limit the skills and credentials of their sessions

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-07 22:00:00.000000

A definition without `credentials` reads as the new default, limited to the declared credentials. Every automation
that exists already gets `"credentials": null` (no limit) written into its definition, so it keeps working as before.
`skills` needs nothing: without it a definition reads as every skill.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
_automations = sa.table("automations", sa.column("id", sa.String), sa.column("data", _JSON))


def upgrade() -> None:
    bind = op.get_bind()
    for automation_id, data in bind.execute(sa.select(_automations.c.id, _automations.c.data)).all():
        if "credentials" in data:
            continue
        bind.execute(
            _automations.update().where(_automations.c.id == automation_id).values(data={**data, "credentials": None})
        )


def downgrade() -> None:
    """Nothing to undo: the code before this revision ignores both fields."""

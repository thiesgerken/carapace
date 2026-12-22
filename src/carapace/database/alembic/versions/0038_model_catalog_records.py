"""What the provider says about each model.

Settings that are stored stay as they are and take precedence. Everything else follows the provider once it has been
listed.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-22

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.add_column("models", sa.Column("catalog", _JSON, nullable=True))


def downgrade() -> None:
    op.drop_column("models", "catalog")

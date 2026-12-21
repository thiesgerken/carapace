"""store the provider and model name with usage and memory costs

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-21 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

_models = sa.table("models", sa.column("id", sa.String), sa.column("provider", sa.String), sa.column("name", sa.String))
# (table, primary key, JSON column) of everything stored with a model ID that is priced or split by subscription.
_USAGE = ("session_usage", "session_id", "tracker")
_MEMORY_COSTS = (
    ("memory_tasks", "id", "estimate"),
    ("memory_tasks", "id", "provenance"),
    ("memory_session_extractions", "id", "provenance"),
    ("memory_digests", "id", "provenance"),
)
_tasks = sa.table(
    "memory_tasks", sa.column("id", sa.BigInteger), sa.column("status", sa.String), sa.column("estimate", _JSON)
)


def _origin_from_id(model_id: str) -> dict:
    """What prices were looked up by so far, for a model that is no longer in the catalog."""
    provider, _, name = model_id.partition(":")
    return {"provider": provider, "name": name} if name else {"provider": None, "name": provider}


def _change_records(table: str, key: str, column: str, change: Callable[[dict], dict]) -> None:
    bind = op.get_bind()
    records = sa.table(table, sa.column(key), sa.column(column, _JSON))
    for record_key, value in bind.execute(sa.select(records.c[key], records.c[column])).all():
        # Tasks without an estimate or provenance yet hold SQL or JSON null; both read as None.
        if value is not None:
            bind.execute(records.update().where(records.c[key] == record_key).values({column: change(value)}))


def _drop_unpriced_estimates() -> None:
    """A task that may still run reuses its estimate, so one without a price would pass the budget gate as free.

    Without an estimate, the task is estimated again, now with the price of its catalog entry.
    """
    bind = op.get_bind()
    may_run = sa.select(_tasks.c.id, _tasks.c.estimate).where(_tasks.c.status.not_in(["done", "cancelled"]))
    for task_id, estimate in bind.execute(may_run).all():
        if estimate is not None and estimate["equivalent_cost_usd"] is None:
            bind.execute(_tasks.update().where(_tasks.c.id == task_id).values(estimate=sa.null()))


def upgrade() -> None:
    _drop_unpriced_estimates()
    catalog = {
        model_id: {"provider": provider, "name": name}
        for model_id, provider, name in op.get_bind().execute(
            sa.select(_models.c.id, _models.c.provider, _models.c.name)
        )
    }

    def origin(model_id: str) -> dict:
        return catalog.get(model_id) or _origin_from_id(model_id)

    _change_records(
        *_USAGE, lambda tracker: tracker | {"origins": {model_id: origin(model_id) for model_id in tracker["models"]}}
    )
    for target in _MEMORY_COSTS:
        _change_records(*target, lambda record: record | {"origin": origin(record["model"])})


def downgrade() -> None:
    _change_records(*_USAGE, lambda tracker: {key: value for key, value in tracker.items() if key != "origins"})
    for target in _MEMORY_COSTS:
        _change_records(*target, lambda record: {key: value for key, value in record.items() if key != "origin"})

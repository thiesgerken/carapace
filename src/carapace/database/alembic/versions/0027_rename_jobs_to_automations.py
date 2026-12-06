"""jobs are automations: the table, the session's origin and reference, its state, and the API key scope

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-06 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

_sessions = sa.table(
    "sessions", sa.column("session_id", sa.String), sa.column("origin", sa.String), sa.column("state", _JSON)
)
_api_keys = sa.table("api_keys", sa.column("id", sa.String), sa.column("scopes", _JSON))


def upgrade() -> None:
    _rename(old="job", new="automation")


def downgrade() -> None:
    _rename(old="automation", new="job")


def _rename(*, old: str, new: str) -> None:
    """Rename every stored use of *old* (job or automation) to *new*: both directions are the same steps."""
    op.rename_table(f"{old}s", f"{new}s")
    with op.batch_alter_table(f"{new}s") as batch_op:
        for column in ("enabled", "user"):
            batch_op.drop_index(f"ix_{old}s_{column}")
            batch_op.create_index(f"ix_{new}s_{column}", [column])

    with op.batch_alter_table("sessions") as batch_op:
        batch_op.drop_constraint(f"ck_sessions_{old}_id_for_{old}_origin", type_="check")
        batch_op.drop_index(f"ix_sessions_{old}_id")
        batch_op.alter_column(f"{old}_id", new_column_name=f"{new}_id", existing_type=sa.String(length=256))

    bind = op.get_bind()
    bind.execute(_sessions.update().where(_sessions.c.origin == old).values(origin=new))
    for session_id, state in bind.execute(
        sa.select(_sessions.c.session_id, _sessions.c.state).where(_sessions.c.state.is_not(None))
    ).all():
        bind.execute(
            _sessions.update().where(_sessions.c.session_id == session_id).values(state=_renamed_state(state, old, new))
        )

    for key_id, scopes in bind.execute(sa.select(_api_keys.c.id, _api_keys.c.scopes)).all():
        renamed = [_renamed_scope(scope, old, new) for scope in scopes]
        if renamed != scopes:
            bind.execute(_api_keys.update().where(_api_keys.c.id == key_id).values(scopes=renamed))

    with op.batch_alter_table("sessions") as batch_op:
        batch_op.create_index(f"ix_sessions_{new}_id", [f"{new}_id"])
        batch_op.create_check_constraint(
            f"ck_sessions_{new}_id_for_{new}_origin", f"(origin = '{new}') = ({new}_id IS NOT NULL)"
        )


def _renamed_state(state: dict[str, Any], old: str, new: str) -> dict[str, Any]:
    """Every stored state has the reference and the latest run (null where unset): a missing one is an error."""
    renamed = {key: value for key, value in state.items() if key not in (f"{old}_id", f"latest_{old}_run")}
    run = state[f"latest_{old}_run"]
    if run is not None:
        run = {key: value for key, value in run.items() if key != f"{old}_id"} | {f"{new}_id": run[f"{old}_id"]}
    return renamed | {
        "origin": new if state["origin"] == old else state["origin"],
        f"{new}_id": state[f"{old}_id"],
        f"latest_{new}_run": run,
    }


def _renamed_scope(scope: str, old: str, new: str) -> str:
    name, separator, access = scope.partition(":")
    return f"{new}s{separator}{access}" if name == f"{old}s" else scope

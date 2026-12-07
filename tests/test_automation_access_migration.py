from __future__ import annotations

from alembic import command
from sqlalchemy import JSON, Boolean, String, Text, column, insert, select, table

from carapace.database.engine import _alembic_config, create_engine_and_factory, migration_connection
from carapace.models.automations import AutomationDefinition, CredentialLimit
from carapace.models.config import DatabaseConfig

_automations = table(
    "automations",
    column("id", String),
    column("user", String),
    column("enabled", Boolean),
    column("name", Text),
    column("prompt", Text),
    column("memory_enabled", Boolean),
    column("data", JSON),
)


def _row(automation_id: str, data: dict[str, object]) -> dict[str, object]:
    base = {"id": automation_id, "user": "thies", "name": "Mail", "prompt": "Sort it.", "enabled": True}
    return base | {"memory_enabled": False, "data": base | data}


def test_existing_automations_stay_unlimited_and_new_ones_are_limited(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0032")
        conn.execute(insert(_automations), [_row("old", {})])

        command.upgrade(cfg, "0034")

        (stored,) = conn.scalars(select(_automations.c.data)).all()
        old = AutomationDefinition.model_validate(stored)
        assert (old.credentials, old.skills, old.knowledge_push) == (None, None, True)
    engine.dispose()
    # A definition written without the fields, as a new one through the API, is limited.
    new = AutomationDefinition.model_validate(_row("new", {})["data"])
    assert (new.credentials, new.knowledge_push) == (CredentialLimit(extra=[]), False)

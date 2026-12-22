from __future__ import annotations

from alembic import command
from sqlalchemy import String, column, insert, select, table

from carapace.database.engine import _alembic_config, create_engine_and_factory
from carapace.database.models import ModelConnectionRow
from carapace.models.config import DatabaseConfig

_connections_before_0040 = table(
    "model_connections", column("prefix", String), column("type", String), column("name", String)
)


def test_existing_connections_are_enabled(tmp_path):
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0039")
        conn.execute(insert(_connections_before_0040), [{"prefix": "a", "type": "anthropic", "name": "Anthropic"}])
        command.upgrade(cfg, "0040")
        enabled = conn.scalars(select(ModelConnectionRow.enabled)).all()
        command.downgrade(cfg, "0039")
        kept = conn.scalars(select(_connections_before_0040.c.prefix)).all()
    engine.dispose()

    assert (enabled, kept) == ([True], ["a"])

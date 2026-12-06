from __future__ import annotations

from datetime import UTC, datetime

from alembic import command
from sqlalchemy import JSON, Boolean, String, column, insert, select, table

from carapace.database.base import UtcDateTime
from carapace.database.engine import _alembic_config, create_engine_and_factory, migration_connection
from carapace.models.config import DatabaseConfig
from carapace.models.session import SessionState

_NOW = datetime(2026, 12, 6, tzinfo=UTC)
_sessions = table(
    "sessions",
    column("session_id", String),
    column("user", String),
    column("origin", String),
    column("created_at", UtcDateTime(timezone=True)),
    column("last_active", UtcDateTime(timezone=True)),
    column("archived", Boolean),
    column("pinned", Boolean),
    column("favorite", Boolean),
    column("state", JSON),
)


def test_every_existing_session_stays_in_the_foreground(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0028")
        state = SessionState.now(origin="user", session_id="chat").model_dump(mode="json")
        stored = {key: value for key, value in state.items() if key != "visibility"}
        flags = {"archived": True, "pinned": False, "favorite": False}
        row = {"session_id": "chat", "user": "thies", "origin": "user", "created_at": _NOW, "last_active": _NOW}
        conn.execute(insert(_sessions), [row | flags | {"state": stored}])

        command.upgrade(cfg, "0029")

        after = table("sessions", column("visibility", String), column("state", JSON))
        ((column_value, loaded),) = conn.execute(select(after.c.visibility, after.c.state)).all()
        assert (column_value, SessionState.model_validate(loaded).visibility) == ("foreground", "foreground")

        command.downgrade(cfg, "0028")

        assert conn.scalar(select(_sessions.c.state)) == stored
    engine.dispose()

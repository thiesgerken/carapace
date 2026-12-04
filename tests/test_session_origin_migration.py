from __future__ import annotations

from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import JSON, String, Text, column, select, table

from carapace.database.engine import _alembic_config, create_engine_and_factory
from carapace.models.config import DatabaseConfig
from carapace.models.session import SessionState
from tests.migration_helpers import insert_session_before_0024

_NOW = datetime(2026, 12, 4, tzinfo=UTC)
_after = table(
    "sessions", column("session_id", String), column("origin", String), column("job_id", String), column("state", JSON)
)
_before = table(
    "sessions",
    column("session_id", String),
    column("channel_type", String),
    column("channel_ref", Text),
    column("state", JSON),
)


def _old_state(session_id: str, channel_type: str, channel_ref: str | None) -> dict:
    state = SessionState.now(origin="user", session_id=session_id).model_dump(mode="json")
    return {key: value for key, value in state.items() if key not in ("origin", "job_id")} | {
        "channel_type": channel_type,
        "channel_ref": channel_ref,
    }


def _insert(conn, session_id: str, channel_type: str, channel_ref: str | None) -> None:
    row = {"session_id": session_id, "user": "thies", "channel_type": channel_type, "channel_ref": channel_ref}
    state = _old_state(session_id, channel_type, channel_ref)
    insert_session_before_0024(conn, row | {"created_at": _NOW, "last_active": _NOW, "state": state})


def test_job_sessions_keep_their_job_and_every_other_session_becomes_the_users(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0023")
        _insert(conn, "web", "web", None)
        _insert(conn, "cli", "cli", None)
        _insert(conn, "nightly-run", "job", "job:nightly")

        command.upgrade(cfg, "0024")

        rows = {sid: (origin, job_id, state) for sid, origin, job_id, state in conn.execute(select(_after))}
        assert {sid: row[:2] for sid, row in rows.items()} == {
            "web": ("user", None),
            "cli": ("user", None),
            "nightly-run": ("job", "nightly"),
        }
        for origin, job_id, state in rows.values():
            loaded = SessionState.model_validate(state)
            assert (loaded.origin, loaded.job_id) == (origin, job_id)
            assert "channel_type" not in state and "channel_ref" not in state

        command.downgrade(cfg, "0023")

        downgraded = {sid: (channel_type, ref) for sid, channel_type, ref, _ in conn.execute(select(_before))}
        assert downgraded == {"web": ("web", None), "cli": ("web", None), "nightly-run": ("job", "job:nightly")}
    engine.dispose()


def test_a_job_session_that_names_no_job_stops_the_migration(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0023")
        _insert(conn, "orphan", "job", None)

        with pytest.raises(RuntimeError, match="names no job"):
            command.upgrade(cfg, "0024")
    engine.dispose()

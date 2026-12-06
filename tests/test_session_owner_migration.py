from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from alembic import command
from sqlalchemy import JSON, Boolean, String, Text, column, insert, select, table

from carapace.database.base import UtcDateTime
from carapace.database.engine import _alembic_config, create_engine_and_factory, migration_connection
from carapace.models.config import DatabaseConfig
from carapace.models.session import SessionState

_NOW = datetime(2026, 12, 6, tzinfo=UTC)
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
_sessions_before = table(
    "sessions",
    column("session_id", String),
    column("user", String),
    column("origin", String),
    column("automation_id", String),
    column("created_at", UtcDateTime(timezone=True)),
    column("last_active", UtcDateTime(timezone=True)),
    column("archived", Boolean),
    column("pinned", Boolean),
    column("favorite", Boolean),
    column("state", JSON),
)
_sessions_after = table(
    "sessions",
    column("session_id", String),
    column("owner_kind", String),
    column("owner_id", String),
    column("state", JSON),
)


def _automation(conn, automation_id: str, persistent_session_id: str | None = None) -> None:
    definition = {"id": automation_id, "user": "thies", "enabled": True, "name": automation_id, "prompt": "p"}
    data = definition | {"persistent_session_id": persistent_session_id}
    conn.execute(insert(_automations), [definition | {"memory_enabled": False, "data": data}])


def _session(conn, session_id: str, automation_id: str | None, *, user: str = "thies") -> dict[str, Any]:
    origin = "automation" if automation_id is not None else "user"
    state = SessionState.now(origin=origin, session_id=session_id).model_dump(mode="json")
    run = {"automation_id": automation_id, "trigger_kind": "cron", "triggered_at": _NOW.isoformat()}
    before = {key: value for key, value in state.items() if key != "owner"} | {
        "automation_id": automation_id,
        "latest_automation_run": run if automation_id is not None else None,
    }
    row = {"session_id": session_id, "user": user, "origin": origin, "automation_id": automation_id}
    flags = {"archived": False, "pinned": False, "favorite": False}
    conn.execute(insert(_sessions_before), [row | flags | {"created_at": _NOW, "last_active": _NOW, "state": before}])
    return before


def test_automations_own_their_runs_and_persistent_sessions(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0027")
        before = {
            "run": _session(conn, "run", "digest"),
            "orphan": _session(conn, "orphan", "gone"),
            "chat": _session(conn, "chat", None),
            "plain": _session(conn, "plain", None),
            "alices": _session(conn, "alices", None, user="alice"),
        }
        _automation(conn, "digest")
        _automation(conn, "planning", persistent_session_id="chat")
        _automation(conn, "dangling", persistent_session_id="missing")
        _automation(conn, "foreign", persistent_session_id="alices")

        command.upgrade(cfg, "0028")

        rows = {sid: (kind, owner_id, state) for sid, kind, owner_id, state in conn.execute(select(_sessions_after))}
        assert {sid: row[:2] for sid, row in rows.items()} == {
            "run": ("automation", "digest"),
            "orphan": (None, None),
            "chat": ("automation", "planning"),
            "plain": (None, None),
            # Saving never checked the persistent session: another user's chat gets no owner.
            "alices": (None, None),
        }
        states = {sid: SessionState.model_validate(row[2]) for sid, row in rows.items()}
        assert states["chat"].owner is not None and states["chat"].owner.id == "planning"
        assert (states["orphan"].origin, states["orphan"].owner) == ("automation", None)

        command.downgrade(cfg, "0027")

        assert (
            dict(conn.execute(select(_sessions_before.c.session_id, _sessions_before.c.state)).tuples().all()) == before
        )
    engine.dispose()


def test_two_automations_claiming_one_session_stop_the_migration(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0027")
        _session(conn, "chat", None)
        _session(conn, "run", "digest")
        _automation(conn, "digest")
        _automation(conn, "planning", persistent_session_id="chat")
        _automation(conn, "review", persistent_session_id="chat")
        _automation(conn, "triage", persistent_session_id="run")

        with pytest.raises(
            RuntimeError,
            match=r"chat: planning \(planning\), review \(review\); run: digest \(digest\), triage \(triage\)",
        ):
            command.upgrade(cfg, "0028")
    engine.dispose()

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from alembic import command
from sqlalchemy import JSON, Boolean, Integer, String, Text, column, insert, select, table

from carapace.database.base import UtcDateTime
from carapace.database.engine import _alembic_config, create_engine_and_factory, migration_connection
from carapace.models.config import DatabaseConfig
from carapace.models.session import SessionState

_NOW = datetime(2026, 12, 6, tzinfo=UTC)
_RUN = {"trigger_kind": "cron", "triggered_at": _NOW.isoformat(), "data": None, "cron_expression": "0 7 * * *"}
_users = table(
    "users",
    column("username", String),
    column("password_hash", String),
    column("enabled", Boolean),
    column("token_version", Integer),
    column("display_name", String),
    column("roles", JSON),
    column("config", JSON),
    column("created_at", UtcDateTime(timezone=True)),
    column("updated_at", UtcDateTime(timezone=True)),
    column("password_changed_at", UtcDateTime(timezone=True)),
)
_api_keys = table(
    "api_keys",
    column("id", String),
    column("prefix", String),
    column("secret_hash", String),
    column("user", String),
    column("name", Text),
    column("scopes", JSON),
    column("created_at", UtcDateTime(timezone=True)),
)


def _sessions(reference: str) -> Any:
    return table(
        "sessions",
        column("session_id", String),
        column("user", String),
        column("origin", String),
        column(reference, String),
        column("created_at", UtcDateTime(timezone=True)),
        column("last_active", UtcDateTime(timezone=True)),
        column("archived", Boolean),
        column("pinned", Boolean),
        column("favorite", Boolean),
        column("state", JSON),
    )


def _definitions(name: str) -> Any:
    return table(
        name,
        column("id", String),
        column("user", String),
        column("enabled", Boolean),
        column("name", Text),
        column("prompt", Text),
        column("memory_enabled", Boolean),
        column("data", JSON),
    )


def _state_before(session_id: str, origin: str, job_id: str | None, run: dict[str, Any] | None) -> dict[str, Any]:
    state = SessionState.now(origin="user", session_id=session_id).model_dump(mode="json")
    kept = {key: value for key, value in state.items() if key not in ("automation_id", "latest_automation_run")}
    return kept | {"origin": origin, "job_id": job_id, "latest_job_run": run}


def _insert_session(
    conn, session_id: str, origin: str, job_id: str | None, run: dict[str, Any] | None
) -> dict[str, Any]:
    row = {
        "session_id": session_id,
        "user": "thies",
        "origin": origin,
        "job_id": job_id,
        "created_at": _NOW,
        "last_active": _NOW,
        "archived": False,
        "pinned": False,
        "favorite": False,
        "state": _state_before(session_id, origin, job_id, run),
    }
    conn.execute(insert(_sessions("job_id")), [row])
    return row["state"]


def test_jobs_become_automations_and_back(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0026")
        conn.execute(
            insert(_users),
            [
                {
                    "username": "thies",
                    "password_hash": "x",
                    "enabled": True,
                    "token_version": 0,
                    "display_name": "Thies",
                    "roles": [],
                    "config": {},
                    "created_at": _NOW,
                    "updated_at": _NOW,
                    "password_changed_at": _NOW,
                }
            ],
        )
        definition = {"id": "digest", "user": "thies", "enabled": True, "name": "Digest", "prompt": "Summarize."}
        conn.execute(insert(_definitions("jobs")), [definition | {"memory_enabled": False, "data": definition}])
        before = {
            "run": _insert_session(conn, "run", "job", "digest", _RUN | {"job_id": "digest"}),
            "persistent": _insert_session(conn, "persistent", "user", None, _RUN | {"job_id": "digest"}),
            "chat": _insert_session(conn, "chat", "user", None, None),
        }
        conn.execute(
            insert(_api_keys),
            [
                {
                    "id": "k",
                    "prefix": "ck_k",
                    "secret_hash": "h",
                    "user": "thies",
                    "name": "",
                    "scopes": ["jobs:write", "sessions:read"],
                    "created_at": _NOW,
                }
            ],
        )

        command.upgrade(cfg, "0027")

        assert conn.scalars(select(_definitions("automations").c.id)).all() == ["digest"]
        sessions = _sessions("automation_id")
        rows = {
            sid: (origin, ref, state)
            for sid, origin, ref, state in conn.execute(
                select(sessions.c.session_id, sessions.c.origin, sessions.c.automation_id, sessions.c.state)
            )
        }
        assert {sid: row[:2] for sid, row in rows.items()} == {
            "run": ("automation", "digest"),
            "persistent": ("user", None),
            "chat": ("user", None),
        }
        states = {sid: row[2] for sid, row in rows.items()}
        assert (states["run"]["origin"], states["run"]["automation_id"]) == ("automation", "digest")
        assert states["persistent"]["latest_automation_run"]["automation_id"] == "digest"
        assert states["chat"]["latest_automation_run"] is None
        assert not any("job_id" in state or "latest_job_run" in state for state in states.values())
        assert conn.scalar(select(_api_keys.c.scopes)) == ["automations:write", "sessions:read"]

        command.downgrade(cfg, "0026")

        old = _sessions("job_id")
        assert dict(conn.execute(select(old.c.session_id, old.c.state)).tuples().all()) == before
        assert conn.scalar(select(old.c.origin).where(old.c.job_id == "digest")) == "job"
        assert conn.scalar(select(_api_keys.c.scopes)) == ["jobs:write", "sessions:read"]
        assert conn.scalars(select(_definitions("jobs").c.id)).all() == ["digest"]
    engine.dispose()

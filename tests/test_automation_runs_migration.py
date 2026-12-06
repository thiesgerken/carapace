from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from alembic import command
from sqlalchemy import JSON, Boolean, Integer, String, Text, column, insert, select, table

from carapace.database.base import UtcDateTime
from carapace.database.engine import _alembic_config, create_engine_and_factory, migration_connection
from carapace.models.config import DatabaseConfig
from carapace.models.session import SessionState

_T0 = datetime(2026, 12, 6, 7, 0, tzinfo=UTC)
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
_events = table(
    "session_events",
    column("session_id", String),
    column("seq", Integer),
    column("timestamp", UtcDateTime(timezone=True)),
    column("data", JSON),
)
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
_runs = table(
    "automation_runs",
    column("automation_id", String),
    column("session_id", String),
    column("trigger_kind", String),
    column("triggered_at", UtcDateTime(timezone=True)),
    column("outcome", String),
    column("turn_id", String),
    column("turn_messages", Integer),
    column("started_at", UtcDateTime(timezone=True)),
    column("ended_at", UtcDateTime(timezone=True)),
)


def _trigger(automation_id: str, minute: int) -> dict[str, Any]:
    fired = _T0.replace(minute=minute).isoformat()
    return {"automation_id": automation_id, "automation_name": automation_id, "kind": "cron", "triggered_at": fired}


def _session(conn, session_id: str, events: list[dict[str, Any]]) -> None:
    state = SessionState.now(origin="automation", session_id=session_id).model_dump(mode="json")
    flags = {"archived": False, "pinned": False, "favorite": False, "created_at": _T0, "last_active": _T0}
    conn.execute(
        insert(_sessions), [{"session_id": session_id, "user": "thies", "origin": "automation", "state": state} | flags]
    )
    conn.execute(
        insert(_events),
        [
            {"session_id": session_id, "seq": seq, "timestamp": _T0.replace(minute=seq), "data": event}
            for seq, event in enumerate(events)
        ],
    )


def test_runs_come_from_the_triggers_of_turns_that_ended(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0031")
        definition = {"id": "mail", "user": "thies", "enabled": True, "name": "mail", "prompt": "p"}
        conn.execute(insert(_automations), [definition | {"memory_enabled": False, "data": definition}])
        _session(
            conn,
            "s",
            [
                # Two runs answered together, then a user message.
                {"role": "user", "content": "run 1", "turn_id": "t1", "trigger": _trigger("mail", 0)},
                {"role": "user", "content": "run 2", "turn_id": "t1", "trigger": _trigger("mail", 1)},
                {"role": "user", "content": "and me", "turn_id": "t1"},
                {"role": "assistant", "content": "done", "turn_id": "t1"},
                # A task_failed verdict. The second run fired during t1, waited, and the user sent it into t2.
                {"role": "user", "content": "run 3", "turn_id": "t2", "trigger": _trigger("mail", 4)},
                {"role": "user", "content": "run 3b", "turn_id": "t2", "trigger": _trigger("mail", 2)},
                {"role": "assistant", "content": "cannot", "turn_id": "t2", "final_status": "warning"},
                # Stopped.
                {"role": "user", "content": "run 4", "turn_id": "t3", "trigger": _trigger("mail", 7)},
                {"role": "error", "content": "The previous turn was interrupted before completion."},
                # Of an automation deleted since.
                {"role": "user", "content": "run 5", "turn_id": "t4", "trigger": _trigger("gone", 9)},
                {"role": "error", "content": "Provider down"},
                # Its end cannot be told.
                {"role": "user", "content": "run 6", "turn_id": "t5", "trigger": _trigger("mail", 11)},
            ],
        )
        _session(conn, "old", [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}])

        command.upgrade(cfg, "0032")

        rows = conn.execute(select(_runs).order_by(_runs.c.triggered_at)).mappings().all()
        assert [(r["turn_id"], r["outcome"], r["turn_messages"]) for r in rows] == [
            ("t1", "ok", 3),
            ("t1", "ok", 3),
            ("t2", "failed", 2),
            ("t2", "failed", 2),
            ("t3", "cancelled", 1),
        ]
        # Each run starts where its turn took it: the first two with t1, the late one when it was sent in.
        assert [(r["triggered_at"].minute, r["started_at"].minute, r["ended_at"].minute) for r in rows[:3]] == [
            (0, 0, 3),
            (1, 1, 3),
            (2, 5, 6),
        ]
        assert {r["session_id"] for r in rows} == {"s"}

        command.downgrade(cfg, "0031")
    engine.dispose()

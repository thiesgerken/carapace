"""Rows as older schema revisions stored them, for migration tests that start before the current schema."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from sqlalchemy import JSON, Boolean, Connection, Integer, String, Text, column, insert, table

from carapace.database.base import ModelMessagesJson, UtcDateTime

# `sessions` before 0024, which replaced channel_type/channel_ref with origin/job_id.
_sessions_before_0024 = table(
    "sessions",
    column("session_id", String),
    column("user", String),
    column("channel_type", String),
    column("channel_ref", Text),
    column("created_at", UtcDateTime(timezone=True)),
    column("last_active", UtcDateTime(timezone=True)),
    column("archived", Boolean),
    column("pinned", Boolean),
    column("favorite", Boolean),
    column("state", JSON),
)


def insert_session_before_0024(conn: Connection, row: dict[str, Any]) -> None:
    """*row* with a channel_type (and optionally channel_ref); a model `state` is stored as its JSON, and a
    None one is left out, since sa.JSON would store it as JSON null rather than NULL."""
    state = row.get("state")
    stored = {key: value for key, value in row.items() if key != "state"}
    if state is not None:
        stored["state"] = state_before_0027(state.model_dump(mode="json")) if isinstance(state, BaseModel) else state
    conn.execute(insert(_sessions_before_0024), [{"archived": False, "pinned": False, "favorite": False} | stored])


# What revisions after 0026 added to the stored state: the owner (0028), the visibility (0029), the latest move.
_ADDED_AFTER_0026 = ("owner", "visibility", "latest_move")


def state_before_0027(state: dict[str, Any]) -> dict[str, Any]:
    """A current state dump as 0026 stored it: without what later revisions added, and with the job names 0027
    renamed to automation. 0024 sets origin and job_id."""
    kept = {
        key: value
        for key, value in state.items()
        if key not in (*_ADDED_AFTER_0026, "automation_id", "latest_automation_run")
    }
    run = state["latest_automation_run"]
    if run is not None:
        run = {key: value for key, value in run.items() if key != "automation_id"} | {"job_id": run["automation_id"]}
    return kept | {"latest_job_run": run}


# `session_sentinel` before 0025, which added skill_reads_due.
_sentinel_before_0025 = table(
    "session_sentinel",
    column("session_id", String),
    column("messages", ModelMessagesJson),
    column("synced_entries", Integer),
    column("eval_count", Integer),
)


def insert_sentinel_before_0025(conn: Connection, rows: list[dict[str, Any]]) -> None:
    conn.execute(insert(_sentinel_before_0025), rows)

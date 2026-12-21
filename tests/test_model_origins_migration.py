from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from sqlalchemy import JSON, Column, Connection, MetaData, Table, select

from carapace.database.engine import _alembic_config, create_engine_and_factory, migration_connection
from carapace.models.config import DatabaseConfig, ModelOrigin
from carapace.usage import UsageTracker

_NOW = datetime(2026, 12, 21, tzinfo=UTC)
_TOKENS = {"input_tokens": 1_000_000, "output_tokens": 100_000}
_UNPRICED = {"model": "proxy:flash", "equivalent_cost_usd": None}
_PRICED = {"model": "openai:gpt-5.4", "equivalent_cost_usd": "0.01"}
_IN_CATALOG = {"provider": "openai-chat", "name": "gemini/gemini-3.5-flash"}


def _insert_user(conn: Connection, table: dict[str, Table]) -> None:
    dates = {"created_at": _NOW, "updated_at": _NOW, "password_changed_at": _NOW}
    account = {"username": "u", "password_hash": "", "enabled": True, "token_version": 1, "display_name": ""}
    conn.execute(table["users"].insert(), account | {"roles": [], "config": {}} | dates)


def _insert_sessions(conn: Connection, table: dict[str, Table]) -> None:
    session = {"user": "u", "origin": "user", "created_at": _NOW, "last_active": _NOW, "visibility": "background"}
    flags = {"archived": False, "pinned": False, "favorite": False}
    conn.execute(table["sessions"].insert(), [{"session_id": "s"} | session | flags])
    models = {model_id: _TOKENS for model_id in ("proxy:flash", "proxy:gone", "openai:gpt-5.4", "gemini-3.5-flash")}
    tracker = {"models": models, "categories": {}, "category_by_model": {"agent": models}, "tool_calls": 2}
    conn.execute(table["session_usage"].insert(), {"session_id": "s", "tracker": tracker})


def _insert_memory_tasks(conn: Connection, table: dict[str, Table]) -> None:
    task = {"user": "u", "kind": "session_extract", "spawned_by": "auto", "created_at": _NOW, "attempts": 1}
    billed = {"billed_input_tokens": 0, "billed_output_tokens": 0, "billed_cost_micro_usd": 0}
    records = [
        {"target": "s1", "status": "done", "estimate": _UNPRICED, "provenance": {"model": "proxy:gone"}},
        {"target": "s2", "status": "failed", "estimate": None, "provenance": None},
        # Would run on its stored estimate, and pass the budget gate as free.
        {"target": "s3", "status": "pending", "estimate": _UNPRICED, "provenance": None},
        {"target": "s4", "status": "queued", "estimate": _PRICED, "provenance": None},
    ]
    conn.execute(table["memory_tasks"].insert(), [task | billed | record for record in records])


def test_stored_usage_gets_the_origin_of_its_catalog_entry_or_else_of_its_id(tmp_path: Path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0035")
        schema = MetaData()
        json_columns = {"session_usage": ["tracker"], "memory_tasks": ["estimate", "provenance"]}
        table = {
            name: Table(name, schema, *(Column(c, JSON) for c in json_columns.get(name, [])), autoload_with=conn)
            for name in ("models", "users", "sessions", "session_usage", "memory_tasks")
        }
        conn.execute(table["models"].insert(), {"id": "proxy:flash", "data": {}} | _IN_CATALOG)
        _insert_user(conn, table)
        _insert_sessions(conn, table)
        _insert_memory_tasks(conn, table)
        before = conn.scalar(select(table["session_usage"].c.tracker))

        command.upgrade(cfg, "0036")
        tracker = UsageTracker.model_validate(conn.scalar(select(table["session_usage"].c.tracker)))
        tasks = table["memory_tasks"].c
        costs = conn.execute(select(tasks.estimate, tasks.provenance).order_by(tasks.target)).all()

        command.downgrade(cfg, "0035")
        after = conn.scalar(select(table["session_usage"].c.tracker))
    engine.dispose()

    assert tracker.origins == {
        "proxy:flash": ModelOrigin(**_IN_CATALOG),
        "proxy:gone": ModelOrigin(provider="proxy", name="gone"),
        "openai:gpt-5.4": ModelOrigin(provider="openai", name="gpt-5.4"),
        "gemini-3.5-flash": ModelOrigin(provider=None, name="gemini-3.5-flash"),
    }
    cost = tracker.cost_by_model()
    # A bare name is still priced by the model it matches, an unknown prefix still finds no price.
    assert cost["proxy:flash"] == cost["gemini-3.5-flash"]
    assert cost["proxy:flash"].actual > 0
    assert cost["proxy:gone"].equivalent == 0
    assert costs == [
        (
            _UNPRICED | {"origin": _IN_CATALOG},
            {"model": "proxy:gone", "origin": {"provider": "proxy", "name": "gone"}},
        ),
        (None, None),
        (None, None),
        (_PRICED | {"origin": {"provider": "openai", "name": "gpt-5.4"}}, None),
    ]
    assert after == before

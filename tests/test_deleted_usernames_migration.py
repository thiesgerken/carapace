from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from sqlalchemy import MetaData, Table, select

from carapace.database.engine import _alembic_config, create_engine_and_factory, migration_connection
from carapace.models.config import DatabaseConfig


def test_upgrade_reserves_only_former_owners(tmp_path: Path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    now = datetime(2026, 12, 14, tzinfo=UTC)
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0034")
        schema = MetaData()

        def table(name: str) -> Table:
            return Table(name, schema, autoload_with=conn)

        conn.execute(
            table("users").insert(),
            {
                "username": "live",
                "password_hash": "",
                "enabled": False,
                "token_version": 1,
                "display_name": "",
                "roles": [],
                "config": {},
                "created_at": now,
                "updated_at": now,
                "password_changed_at": now,
            },
        )
        conn.execute(
            table("sessions").insert(),
            [
                {
                    "session_id": str(index),
                    "user": user,
                    "origin": "user",
                    "created_at": now,
                    "last_active": now,
                    "archived": True,
                    "pinned": False,
                    "favorite": False,
                    "visibility": "background",
                }
                for index, user in enumerate(("chat", "chat", "live"))
            ],
        )
        conn.execute(
            table("automations").insert(),
            {
                "id": "a",
                "user": "auto",
                "enabled": False,
                "name": "Mail",
                "prompt": "Sort",
                "memory_enabled": False,
                "data": {},
            },
        )
        conn.execute(
            table("notification_subscriptions").insert(),
            {"id": "n", "user": "push", "endpoint": "https://example.test", "expires_at": now, "data": {}},
        )
        conn.execute(
            table("auth_sessions").insert(),
            {"id": "s", "user": "login", "user_agent": "", "created_at": now, "revoked_at": now, "expires_at": now},
        )

        command.upgrade(cfg, "0035")
        assert set(conn.scalars(select(table("deleted_usernames").c.username))) == {"chat", "auto", "push", "login"}
        command.downgrade(cfg, "0034")
        assert set(conn.scalars(select(table("sessions").c.user))) == {"chat", "live"}
    engine.dispose()

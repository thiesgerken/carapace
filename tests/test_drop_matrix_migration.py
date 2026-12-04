from __future__ import annotations

from datetime import UTC, datetime

from alembic import command
from loguru import logger
from sqlalchemy import JSON, Connection, String, column, insert, select, table, update

from carapace.database.engine import _alembic_config, create_engine_and_factory, migration_connection
from carapace.database.models import SessionEventRow, SessionRow, User
from carapace.models.config import DatabaseConfig
from carapace.models.session import SessionState
from carapace.models.user import UserConfig
from tests.migration_helpers import insert_session_before_0024

_raw_users = table("users", column("username", String), column("config", JSON))
_NOW = datetime(2026, 12, 4, tzinfo=UTC)
_MATRIX = {"enabled": True, "homeserver": "https://matrix.example.com", "user_id": "@bot:example.com"}


def _insert_user_with_matrix(conn: Connection, username: str) -> None:
    user = {"username": username, "password_hash": "x", "config": UserConfig(), "created_at": _NOW}
    conn.execute(insert(User), [user | {"updated_at": _NOW, "password_changed_at": _NOW}])
    # The current UserConfig has no channels; a row from before 0023 has them.
    config = conn.scalar(select(_raw_users.c.config).where(_raw_users.c.username == username))
    conn.execute(
        update(_raw_users)
        .where(_raw_users.c.username == username)
        .values(config=config | {"channels": {"matrix": _MATRIX}})
    )


def _insert_user_without_matrix(conn: Connection, username: str) -> None:
    """Like every config the old model saved: a default, disabled channel."""
    user = {"username": username, "password_hash": "x", "config": UserConfig(), "created_at": _NOW}
    conn.execute(insert(User), [user | {"updated_at": _NOW, "password_changed_at": _NOW}])
    config = conn.scalar(select(_raw_users.c.config).where(_raw_users.c.username == username))
    channels = {"matrix": {"enabled": False, "homeserver": "", "device_name": "carapace"}}
    conn.execute(
        update(_raw_users).where(_raw_users.c.username == username).values(config=config | {"channels": channels})
    )


def _upgrade_logging_warnings(cfg, revision: str) -> list[str]:
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING", format="{message}")
    try:
        command.upgrade(cfg, revision)
    finally:
        logger.remove(sink)
    return warnings


def _insert_session(conn: Connection, session_id: str, channel_type: str) -> None:
    row = {"session_id": session_id, "user": "thies", "channel_type": channel_type, "created_at": _NOW}
    insert_session_before_0024(
        conn, row | {"last_active": _NOW, "state": SessionState.now(origin="user", session_id=session_id)}
    )
    conn.execute(insert(SessionEventRow), [{"session_id": session_id, "seq": 0, "data": {"role": "user"}}])


def test_the_migration_drops_matrix_sessions_and_settings_and_names_the_files_left_behind(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0022")
        _insert_user_with_matrix(conn, "thies")
        _insert_session(conn, "matrix-room", "matrix")
        _insert_session(conn, "web-chat", "web")

        warnings = _upgrade_logging_warnings(cfg, "0023")

        assert conn.scalars(select(SessionRow.session_id)).all() == ["web-chat"]
        assert conn.scalars(select(SessionEventRow.session_id)).all() == ["web-chat"]
        config = conn.scalar(select(_raw_users.c.config))
        assert "channels" not in config
        UserConfig.model_validate(config)
        [warning] = warnings
        assert "safe to delete" in warning
        assert "$CARAPACE_DATA_DIR/sessions/matrix-room" in warning
        assert "web-chat" not in warning
        assert "matrix_token.yaml" in warning
        assert "knowledge repos are kept" in warning
    engine.dispose()


def test_the_migration_stays_quiet_where_matrix_was_never_set_up(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0022")
        _insert_user_without_matrix(conn, "ada")
        _insert_session(conn, "web-chat", "web")

        assert _upgrade_logging_warnings(cfg, "0023") == []
        assert "channels" not in conn.scalar(select(_raw_users.c.config))
    engine.dispose()

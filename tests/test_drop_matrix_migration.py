from __future__ import annotations

from datetime import UTC, datetime

from alembic import command
from loguru import logger
from sqlalchemy import JSON, Connection, String, column, insert, select, table, update

from carapace.database.engine import _alembic_config, create_engine_and_factory
from carapace.database.models import SessionEventRow, SessionRow, User
from carapace.models.config import DatabaseConfig
from carapace.models.session import SessionState
from carapace.models.user import UserConfig

_raw_users = table("users", column("username", String), column("config", JSON))
_NOW = datetime(2026, 12, 4, tzinfo=UTC)
_MATRIX = {"enabled": True, "homeserver": "https://matrix.example.com", "user_id": "@bot:example.com"}


def _insert_user_with_matrix(conn: Connection, username: str) -> None:
    user = {"username": username, "password_hash": "x", "config": UserConfig(), "created_at": _NOW}
    conn.execute(insert(User), [user | {"updated_at": _NOW, "password_changed_at": _NOW}])
    # The current UserConfig has no channels; a row from before 0023 has them.
    config = conn.scalar(select(_raw_users.c.config))
    conn.execute(update(_raw_users).values(config=config | {"channels": {"matrix": _MATRIX}}))


def _insert_session(conn: Connection, session_id: str, channel_type: str) -> None:
    row = {"session_id": session_id, "user": "thies", "channel_type": channel_type, "created_at": _NOW}
    conn.execute(insert(SessionRow), [row | {"last_active": _NOW, "state": SessionState.now(session_id=session_id)}])
    conn.execute(insert(SessionEventRow), [{"session_id": session_id, "seq": 0, "data": {"role": "user"}}])


def test_the_migration_drops_matrix_sessions_and_settings_and_names_the_files_left_behind(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0022")
        _insert_user_with_matrix(conn, "thies")
        _insert_session(conn, "matrix-room", "matrix")
        _insert_session(conn, "web-chat", "web")

        warnings: list[str] = []
        sink = logger.add(warnings.append, level="WARNING", format="{message}")
        try:
            command.upgrade(cfg, "0023")
        finally:
            logger.remove(sink)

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
    engine.dispose()

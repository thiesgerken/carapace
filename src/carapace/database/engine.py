from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Any

from sqlalchemy import Connection, CursorResult, Engine, Result, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from ..models.config import DatabaseConfig

SessionFactory = sessionmaker[Session]

_ALEMBIC_DIR = Path(__file__).resolve().parent / "alembic"


def affected_rows(result: Result[Any]) -> int:
    """Rows an UPDATE or DELETE touched.

    Session.execute is typed to return a plain Result, but for an UPDATE or DELETE it is a CursorResult.
    """
    assert isinstance(result, CursorResult)
    return result.rowcount


class SecretNotSavedError(RuntimeError):
    """The database rejected a write that has a secret in its values."""


class saving_secrets:  # noqa: N801 - reads like contextlib.suppress
    """Put around a transaction that writes secrets: reports a database error without the values.

    ``hide_parameters`` keeps them out of SQLAlchemy's message only. loguru also prints the variables of SQLAlchemy's
    frames, and PostgreSQL quotes the failing row, so nothing of the original error is left in the new one. That is also
    why this is no ``@contextmanager``: contextlib's frame has the original error in a variable.
    """

    def __enter__(self) -> None:
        pass

    def __exit__(
        self, _type: type[BaseException] | None, exc: BaseException | None, _traceback: TracebackType | None
    ) -> None:
        if not isinstance(exc, SQLAlchemyError):
            return
        reason = exc.orig if isinstance(exc, DBAPIError) else exc
        error = SecretNotSavedError(f"The database rejected the change ({type(reason).__name__})")
        try:
            raise error
        finally:
            # "from None" only hides it, and Starlette's middleware raises errors again "from" their context.
            error.__context__ = None


def _is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


def resolve_database_url(url: str, data_dir: Path | None) -> str:
    """Rebase a relative SQLite file path under *data_dir*.

    Without this, the default ``sqlite:///carapace.db`` would land in the process
    working directory instead of beside the configured data tree. Absolute paths,
    ``:memory:``, and non-SQLite URLs are returned unchanged.
    """
    if data_dir is None or not _is_sqlite(url):
        return url
    parsed = make_url(url)
    database = parsed.database
    if not database or database == ":memory:" or Path(database).is_absolute():
        return url
    return str(parsed.set(database=str((data_dir / database).resolve())))


def create_engine_and_factory(db_config: DatabaseConfig, data_dir: Path | None = None) -> tuple[Engine, SessionFactory]:
    """Build a sync SQLAlchemy engine + session factory for the configured URL.

    A relative SQLite path is resolved under *data_dir* when given.
    """
    url = resolve_database_url(db_config.url, data_dir)
    # Bound values include tokens and API keys, and errors end up in logs, session events and the chat.
    kwargs: dict[str, Any] = {"echo": db_config.echo, "future": True, "hide_parameters": True}

    if _is_sqlite(url):
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs["pool_size"] = db_config.pool_size
        kwargs["max_overflow"] = db_config.max_overflow
        kwargs["pool_pre_ping"] = True

    engine = create_engine(url, **kwargs)

    if _is_sqlite(url):
        _install_sqlite_pragmas(engine)

    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return engine, factory


def _run_sqlite_pragmas(dbapi_conn: Any, *pragmas: str) -> None:
    # foreign_keys cannot be set mid-transaction; toggle autocommit (Python 3.12+ sqlite3).
    previous_autocommit = getattr(dbapi_conn, "autocommit", None)
    try:
        if previous_autocommit is not None:
            dbapi_conn.autocommit = True
    except Exception:  # pragma: no cover - driver without autocommit attr
        previous_autocommit = None
    cursor = dbapi_conn.cursor()
    try:
        for pragma in pragmas:
            cursor.execute(pragma)
    finally:
        cursor.close()
        if previous_autocommit is not None:
            dbapi_conn.autocommit = previous_autocommit


def _install_sqlite_pragmas(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
        _run_sqlite_pragmas(dbapi_conn, "PRAGMA journal_mode=WAL", "PRAGMA foreign_keys=ON")


def _alembic_config(url: str) -> Any:
    from alembic.config import Config as AlembicConfig

    cfg = AlembicConfig()
    cfg.set_main_option("script_location", str(_ALEMBIC_DIR))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@contextmanager
def migration_connection(engine: Engine) -> Generator[Connection]:
    """One transaction for Alembic to migrate in.

    On SQLite with foreign keys off: Alembic's batch mode recreates a table to alter it, and the
    DROP TABLE of the old one would, with them on, cascade into every row that references it. The
    pragma only takes effect outside a transaction, so it is set around this one, and a
    foreign_key_check before the commit fails the migration on any reference it left dangling.
    """
    with engine.connect() as connection:
        if not _is_sqlite(str(engine.url)):
            with connection.begin():
                yield connection
            return
        dbapi_conn = connection.connection.dbapi_connection
        _run_sqlite_pragmas(dbapi_conn, "PRAGMA foreign_keys=OFF")
        try:
            with connection.begin():
                yield connection
                dangling = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
                if dangling:
                    raise RuntimeError(f"Migration left references to missing rows (table, rowid, parent): {dangling}")
        finally:
            _run_sqlite_pragmas(dbapi_conn, "PRAGMA foreign_keys=ON")


def run_migrations(engine: Engine) -> None:
    """Upgrade the database to the latest Alembic revision, reusing the app engine."""
    from alembic import command

    cfg = _alembic_config(str(engine.url))
    with migration_connection(engine) as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")

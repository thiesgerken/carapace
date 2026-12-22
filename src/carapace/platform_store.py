from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, select

from .database.engine import SessionFactory, saving_secrets
from .database.models import ModelConnectionRow, ModelConnectionSyncRow, ModelRow, PlatformSettingRow
from .models.config import AgentConfig, AvailableModelEntry, Config, ConnectionSync, ModelConnection, SessionsConfig

# Scalar agent fields persisted under the platform_settings 'agent' row (everything except
# connections and available_models, which live in their own tables).
_AGENT_SCALAR_FIELDS = (
    "model",
    "sentinel_model",
    "title_model",
    "compaction_model",
    "memory_low_model",
    "memory_high_model",
    "compaction",
    "default_session_budget",
    "max_parallel_llm",
    "max_sentinel_calls_per_exec",
    "sentinel_domain_batch_window_ms",
    "sentinel_timeout_seconds",
    "tool_output_max_chars",
)


def _connection_to_row(connection: ModelConnection) -> ModelConnectionRow:
    return ModelConnectionRow(**connection.model_dump(mode="json"), api_key=connection.api_key)


def _model_to_row(entry: AvailableModelEntry) -> ModelRow:
    return ModelRow(
        id=entry.model_id,
        connection=entry.connection.prefix,
        name=entry.name,
        catalog=entry.catalog,
        gone=entry.gone,
        data=entry.model_dump(mode="json", exclude={"id", "name", "provider"}, exclude_defaults=True),
    )


def _dedup_models(entries: list[AvailableModelEntry]) -> list[AvailableModelEntry]:
    """Collapse duplicate ``model_id`` rows (last wins) so they map to a unique PK in ``models``.

    Mirrors ``agent_available_model_entries`` — a config listing the same id twice stays valid.
    """
    by_id: dict[str, AvailableModelEntry] = {}
    for entry in entries:
        by_id[entry.model_id] = entry
    return list(by_id.values())


def _agent_scalars(agent: AgentConfig) -> dict[str, object]:
    return agent.model_dump(mode="json", include=set(_AGENT_SCALAR_FIELDS))


class PlatformSettingsStore:
    """DB-backed runtime platform config (model connections and catalog + scalar agent/sessions settings).

    The in-memory ``Config`` stays the single read surface for the app; this store is the
    *source* (startup overlay) and the *write path* for the admin "platform settings" UI.
    """

    def __init__(self, session_factory: SessionFactory):
        self._session_factory = session_factory

    # --- model_connections and models tables ---

    def load_catalog(self) -> tuple[list[ModelConnection], list[AvailableModelEntry]]:
        with self._session_factory() as db:
            connection_rows = db.scalars(select(ModelConnectionRow).order_by(ModelConnectionRow.name)).all()
            model_rows = db.scalars(select(ModelRow).order_by(ModelRow.id)).all()
        connections = {
            row.prefix: ModelConnection.model_validate(
                {field: getattr(row, field) for field in ModelConnection.model_fields}
            )
            for row in connection_rows
        }
        models = [
            AvailableModelEntry(
                id=row.id,
                connection=connections[row.connection],
                name=row.name,
                catalog=row.catalog,
                gone=row.gone,
                **row.data,
            )
            for row in model_rows
        ]
        return list(connections.values()), models

    def save_agent_config(self, agent: AgentConfig) -> None:
        """Persist the full agent config: replace connections, model catalog + scalar 'agent' row in one txn."""
        with saving_secrets(), self._session_factory.begin() as db:
            db.execute(delete(ModelRow))
            db.execute(delete(ModelConnectionRow))
            db.add_all(_connection_to_row(connection) for connection in agent.connections)
            db.flush()
            db.add_all(_model_to_row(entry) for entry in _dedup_models(agent.available_models))
            db.merge(PlatformSettingRow(key="agent", data=_agent_scalars(agent)))
            prefixes = [connection.prefix for connection in agent.connections]
            db.execute(delete(ModelConnectionSyncRow).where(ModelConnectionSyncRow.prefix.not_in(prefixes)))

    # --- model_connection_syncs table ---

    def load_syncs(self) -> dict[str, ConnectionSync]:
        with self._session_factory() as db:
            return {
                row.prefix: ConnectionSync(
                    synced_at=row.synced_at, unreachable_since=row.unreachable_since, error=row.error
                )
                for row in db.scalars(select(ModelConnectionSyncRow))
            }

    def record_sync(self, prefix: str, *, error: str | None) -> None:
        """Note that a sync of the connection just succeeded, or failed with *error*."""
        now = datetime.now(tz=UTC)
        with self._session_factory.begin() as db:
            row = db.get(ModelConnectionSyncRow, prefix)
            if row is None:
                row = ModelConnectionSyncRow(prefix=prefix)
                db.add(row)
            row.error = error
            if error is None:
                row.synced_at, row.unreachable_since = now, None
            elif row.unreachable_since is None:
                row.unreachable_since = now

    def clear_sync_failure(self, prefix: str) -> None:
        with self._session_factory.begin() as db:
            row = db.get(ModelConnectionSyncRow, prefix)
            if row is not None:
                row.unreachable_since, row.error = None, None

    # --- platform_settings table ---

    def load_section(self, key: str) -> dict[str, object] | None:
        with self._session_factory() as db:
            row = db.get(PlatformSettingRow, key)
            return dict(row.data) if row is not None else None

    def save_section(self, key: str, data: dict[str, object]) -> None:
        with self._session_factory.begin() as db:
            db.merge(PlatformSettingRow(key=key, data=data))

    # --- assembly / overlay ---

    def assemble_agent_config(self, file_agent: AgentConfig) -> AgentConfig:
        """Build an AgentConfig from DB models + DB scalars, falling back to *file_agent* per field.

        ``AgentConfig.model_validate`` re-runs ``_defaults_listed_in_available_models``, so a
        stray default/model mismatch surfaces here.
        """
        connections, models = self.load_catalog()
        scalars = self.load_section("agent") or {}
        stored = {field: scalars[field] for field in _AGENT_SCALAR_FIELDS if field in scalars}
        if models:
            stored |= {"connections": connections, "available_models": models}
        return AgentConfig.model_validate(dict(file_agent) | stored)

    def assemble_sessions_config(self, file_sessions: SessionsConfig) -> SessionsConfig:
        data = self.load_section("sessions")
        return SessionsConfig.model_validate(data) if data is not None else file_sessions

    def overlay_config(self, config: Config) -> Config:
        """Return a Config copy with ``agent`` and ``sessions`` sourced from the DB."""
        return config.model_copy(
            update={
                "agent": self.assemble_agent_config(config.agent),
                "sessions": self.assemble_sessions_config(config.sessions),
            }
        )

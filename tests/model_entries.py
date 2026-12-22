"""Catalog entries for tests that only care about the models, not about how they are connected."""

from __future__ import annotations

from typing import Any

from carapace.models.config import AgentConfig, AvailableModelEntry, ConnectionType, ModelConnection, Secret


def model_entry(
    model_id: str, *, base_url: str | None = None, api_key: Secret | None = None, **fields: Any
) -> AvailableModelEntry:
    """The entry for ``provider:name``; an ID that names no provider gets the unpriced provider ``test``.

    *base_url* (for OpenAI providers) makes it a self-hosted one. *fields* go into the entry, e.g. an ``id``.
    """
    provider, _, name = model_id.rpartition(":")
    if not provider:
        provider, fields = "test", {"id": model_id} | fields
    connection = ModelConnection.from_environment(provider).model_copy(update={"api_key": api_key})
    if base_url is not None:
        connection = connection.model_copy(update={"type": ConnectionType.openai_compatible, "base_url": base_url})
    return AvailableModelEntry(connection=connection, name=name, **fields)


def agent_config(*entries: AvailableModelEntry, **agent: Any) -> AgentConfig:
    """An agent config with the catalog *entries*, whose first one is the default for the required roles."""
    connections = {entry.connection.prefix: entry.connection for entry in entries}
    roles = dict.fromkeys(("model", "sentinel_model", "title_model"), entries[0].model_id)
    return AgentConfig(connections=list(connections.values()), available_models=list(entries), **roles | agent)

"""Keeps what the providers say about the models up to date."""

from __future__ import annotations

import asyncio

from loguru import logger

from ..model_catalog import CatalogError
from ..models.config import ConnectionType, ModelConnection
from .model_catalogs import fetch_connection_catalog, has_catalog, with_catalog
from .platform_config import store_agent_config
from .state import server_module

server = server_module()

_INTERVAL_SECONDS = 24 * 3600


async def sync_connection(connection: ModelConnection) -> None:
    """Update the models of *connection* from its provider. Adds and removes none, and a failure changes none."""
    if connection.type is ConnectionType.chatgpt and not server._codex_accounts.connected_users():
        # Nothing is wrong with the connection. Its list needs a user's login, and nobody has one yet.
        return
    listing, error = None, None
    try:
        listing = await fetch_connection_catalog(connection, server._codex_accounts)
    except CatalogError as exc:
        error = str(exc)
        logger.warning(f"Catalog sync of the connection {connection.prefix!r} failed: {error}")
    agent = server._config.agent
    if connection not in agent.connections:
        # Changed or removed while the provider answered.
        return
    if listing is not None:
        entries = with_catalog(agent.available_models, connection.prefix, listing)
        # Mostly nothing changed. Then the active sessions can keep their models.
        if entries != agent.available_models:
            store_agent_config(agent.model_copy(update={"available_models": entries}))
    server._platform_store.record_sync(connection.prefix, error=error)


async def sync_catalogs() -> None:
    """Sync all connections at once, so that a slow one does not delay the others."""
    connections = [connection for connection in server._config.agent.connections if has_catalog(connection)]
    await asyncio.gather(*(sync_connection(connection) for connection in connections))


async def catalog_sync_loop() -> None:
    while True:
        await sync_catalogs()
        await asyncio.sleep(_INTERVAL_SECONDS)

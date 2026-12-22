"""Keeps what the providers say about the models up to date."""

from __future__ import annotations

import asyncio
import traceback

from loguru import logger

from ..model_catalog import CatalogError
from ..models.config import ConnectionType, ModelConnection
from .model_catalogs import fetch_connection_catalog, has_catalog, listed_names, with_catalog
from .platform_config import store_agent_config
from .state import server_module

server = server_module()

_INTERVAL_SECONDS = 24 * 3600


def _log_unexpected(what: str, error: Exception) -> None:
    """Without the message and loguru's variables, both of which can hold a connection's key."""
    where = "".join(traceback.format_tb(error.__traceback__))
    logger.error(f"{what} failed: {type(error).__name__}\n{where}")


async def sync_connection(connection: ModelConnection) -> None:
    """Update the models of *connection* from its provider. Adds and removes none, and a failure changes none."""
    needs_login = connection.type is ConnectionType.chatgpt and not server._codex_accounts.connected_users()
    if needs_login or not connection.enabled:
        # Nothing is wrong with the connection, whatever an earlier sync said. ChatGPT's list needs a user's login, and
        # nobody has one now.
        server._platform_store.clear_sync_failure(connection.prefix)
        return
    what = f"Catalog sync of the connection {connection.prefix!r}"
    listed_before = listed_names(server._config.agent.available_models, connection.prefix)
    listing, error = None, None
    try:
        listing = await fetch_connection_catalog(connection, server._codex_accounts)
    except CatalogError as exc:
        error = str(exc)
        logger.warning(f"{what} failed: {error}")
    except Exception as exc:
        error = "Unexpected error, see the server's log"
        _log_unexpected(what, exc)
    agent = server._config.agent
    if connection not in agent.connections:
        # Changed or removed while the provider answered.
        return
    if listing is not None:
        entries = with_catalog(agent.available_models, connection.prefix, listing, listed_before=listed_before)
        # Mostly nothing changed. Then the active sessions can keep their models.
        if entries != agent.available_models:
            store_agent_config(agent.model_copy(update={"available_models": entries}))
    server._platform_store.record_sync(connection.prefix, error=error)


async def sync_catalogs() -> None:
    """Sync all connections at once, so that a slow or failing one does not hold up the others.

    Only once an admin has saved a catalog: a sync stores the whole agent config, and an instance that runs on the
    built-in models would then miss the newer ones of later releases.
    """
    _, stored_models = server._platform_store.load_catalog()
    if not stored_models:
        return
    connections = [connection for connection in server._config.agent.connections if has_catalog(connection)]
    results = await asyncio.gather(*map(sync_connection, connections), return_exceptions=True)
    for connection, result in zip(connections, results, strict=True):
        if isinstance(result, Exception):
            _log_unexpected(f"Catalog sync of the connection {connection.prefix!r}", result)


async def catalog_sync_loop() -> None:
    while True:
        try:
            await sync_catalogs()
        except Exception as exc:
            # Such as a database that is unavailable for a moment, which must not end the sync until the next restart.
            _log_unexpected("Catalog sync", exc)
        await asyncio.sleep(_INTERVAL_SECONDS)

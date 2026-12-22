"""The provider's listing of a connection, and what it says about the models that are already in use."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ..codex_auth import CodexAccounts
from ..model_catalog import CatalogError, CatalogModel, fetch_chatgpt_catalog, fetch_litellm_catalog
from ..models.config import AvailableModelEntry, ConnectionType, ModelConnection

_CATALOG_TYPES = frozenset({ConnectionType.litellm, ConnectionType.chatgpt})


def has_catalog(connection: ModelConnection) -> bool:
    return connection.type in _CATALOG_TYPES


@dataclass(frozen=True, slots=True)
class Listing:
    models: list[CatalogModel]
    # False if a model can be missing although the provider still offers it.
    complete: bool = True


async def fetch_connection_catalog(connection: ModelConnection, accounts: CodexAccounts) -> Listing:
    try:
        api_key = connection.api_key.resolve().get_secret_value() if connection.api_key is not None else None
    except ValueError as exc:
        raise CatalogError(str(exc)) from exc
    match connection.type:
        case ConnectionType.litellm if connection.base_url is not None:
            return Listing(await fetch_litellm_catalog(connection.base_url, api_key))
        case ConnectionType.chatgpt:
            catalog = await fetch_chatgpt_catalog(accounts.connected_providers())
            return Listing(catalog.models, complete=not catalog.failed_users)
        case _:
            raise CatalogError(f"Connections of type {connection.type.value!r} have no model list.")


def with_catalog(entries: Iterable[AvailableModelEntry], prefix: str, listing: Listing) -> list[AvailableModelEntry]:
    """*entries* with what the *listing* of the connection *prefix* says. A model that isn't listed keeps its record."""
    listed = {model.name: model for model in listing.models}

    def updated(entry: AvailableModelEntry) -> AvailableModelEntry:
        if entry.connection.prefix != prefix:
            return entry
        if entry.name in listed:
            return entry.model_copy(update={"catalog": listed[entry.name], "gone": False})
        return entry.model_copy(update={"gone": True}) if listing.complete else entry

    return [updated(entry) for entry in entries]

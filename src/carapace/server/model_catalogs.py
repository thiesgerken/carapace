"""The provider's listing of a connection, and what it says about the models that are already in use."""

from __future__ import annotations

from collections.abc import Iterable

from ..model_catalog import CatalogError, CatalogModel, fetch_litellm_catalog
from ..models.config import AvailableModelEntry, ConnectionType, ModelConnection

_CATALOG_TYPES = frozenset({ConnectionType.litellm})


def has_catalog(connection: ModelConnection) -> bool:
    return connection.type in _CATALOG_TYPES


async def fetch_connection_catalog(connection: ModelConnection) -> list[CatalogModel]:
    try:
        api_key = connection.api_key.resolve().get_secret_value() if connection.api_key is not None else None
    except ValueError as exc:
        raise CatalogError(str(exc)) from exc
    match connection.type:
        case ConnectionType.litellm if connection.base_url is not None:
            return await fetch_litellm_catalog(connection.base_url, api_key)
        case _:
            raise CatalogError(f"Connections of type {connection.type.value!r} have no model list.")


def with_catalog(
    entries: Iterable[AvailableModelEntry], prefix: str, models: Iterable[CatalogModel]
) -> list[AvailableModelEntry]:
    """*entries* with what the listing of the connection *prefix* says. A model that isn't listed keeps its record."""
    listed = {model.name: model for model in models}
    return [
        entry.model_copy(update={"catalog": listed[entry.name]})
        if entry.connection.prefix == prefix and entry.name in listed
        else entry
        for entry in entries
    ]

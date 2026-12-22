"""The provider's listing of a connection, and what it says about the models that are already in use."""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from decimal import Decimal

from ..codex_auth import CodexAccounts
from ..model_catalog import (
    CatalogError,
    CatalogModel,
    TokenPrice,
    fetch_anthropic_catalog,
    fetch_chatgpt_catalog,
    fetch_google_catalog,
    fetch_litellm_catalog,
    fetch_openai_catalog,
    fetch_openai_compatible_catalog,
    fetch_openrouter_catalog,
)
from ..models.config import AgentConfig, AvailableModelEntry, ConnectionType, ModelConnection, ModelOrigin
from ..usage import list_token_price


@dataclass(frozen=True)
class _ProviderEndpoint:
    """Where the provider's own API is, and the variables that its SDK reads."""

    base_url: str
    key_variables: tuple[str, ...]
    base_url_variable: str | None = None


# Requests to these types go wherever the SDK's variable points, with the key from the environment. The listing has to
# follow, or a proxy's key would be sent to the provider.
_PROVIDER_ENDPOINTS = {
    ConnectionType.openai: _ProviderEndpoint("https://api.openai.com/v1", ("OPENAI_API_KEY",), "OPENAI_BASE_URL"),
    ConnectionType.anthropic: _ProviderEndpoint(
        "https://api.anthropic.com", ("ANTHROPIC_API_KEY",), "ANTHROPIC_BASE_URL"
    ),
    ConnectionType.google: _ProviderEndpoint(
        "https://generativelanguage.googleapis.com", ("GOOGLE_API_KEY", "GEMINI_API_KEY"), "GOOGLE_GEMINI_BASE_URL"
    ),
    ConnectionType.openrouter: _ProviderEndpoint("https://openrouter.ai/api/v1", ("OPENROUTER_API_KEY",)),
}
_CATALOG_TYPES = _PROVIDER_ENDPOINTS.keys() | {
    ConnectionType.litellm,
    ConnectionType.openai_compatible,
    ConnectionType.chatgpt,
}


def has_catalog(connection: ModelConnection) -> bool:
    return connection.type in _CATALOG_TYPES


def _endpoint(connection: ModelConnection) -> tuple[str, str | None]:
    """Base URL and key that requests to *connection* use."""
    try:
        api_key = connection.api_key.resolve().get_secret_value() if connection.api_key is not None else None
    except ValueError as exc:
        raise CatalogError(str(exc)) from exc
    if connection.base_url is not None:
        return connection.base_url, api_key
    provider = _PROVIDER_ENDPOINTS[connection.type]
    redirect = os.environ.get(provider.base_url_variable) if provider.base_url_variable is not None else None
    api_key = api_key or next(filter(None, map(os.environ.get, provider.key_variables)), None)
    # Only an endpoint of the operator's own may do without a key.
    if api_key is None and not redirect:
        variables = " or ".join(provider.key_variables)
        raise CatalogError(f"{connection.name} has no API key. Add one to the connection or set {variables}.")
    return redirect or provider.base_url, api_key


@dataclass(frozen=True, slots=True)
class Listing:
    models: list[CatalogModel]
    # False if a model can be missing although the provider still offers it.
    complete: bool = True
    # The names of models that the provider hasn't loaded, so it may not say everything it said before.
    not_loaded: Collection[str] = frozenset()


async def fetch_connection_catalog(connection: ModelConnection, accounts: CodexAccounts) -> Listing:
    if not has_catalog(connection):
        raise CatalogError(f"Connections of type {connection.type.value!r} have no model list.")
    if not connection.enabled:
        raise CatalogError(f"{connection.name} is disabled.")
    if connection.type is ConnectionType.chatgpt:
        catalog = await fetch_chatgpt_catalog(accounts.connected_providers())
        return Listing(catalog.models, complete=not catalog.failed_users)
    return await _fetch_from_endpoint(connection)


async def _fetch_from_endpoint(connection: ModelConnection) -> Listing:
    base_url, api_key = _endpoint(connection)
    match connection.type:
        case ConnectionType.litellm:
            return Listing(await fetch_litellm_catalog(base_url, api_key))
        case ConnectionType.openai:
            return Listing(await fetch_openai_catalog(base_url, api_key))
        case ConnectionType.anthropic:
            return Listing(await fetch_anthropic_catalog(base_url, api_key))
        case ConnectionType.google:
            return Listing(await fetch_google_catalog(base_url, api_key))
        case ConnectionType.openrouter:
            return Listing(await fetch_openrouter_catalog(base_url, api_key))
        case _:
            catalog = await fetch_openai_compatible_catalog(base_url, api_key)
            return Listing(catalog.models, not_loaded=catalog.not_loaded)


def estimated_price(origin: ModelOrigin, catalog: CatalogModel | None) -> TokenPrice | None:
    """carapace's own list price, only if the provider reports none. None if that isn't known either."""
    return None if catalog is not None and catalog.price is not None else list_token_price(origin)


def ordered_connections(agent: AgentConfig) -> list[ModelConnection]:
    """What the instance runs on comes first, and what is disabled last.

    The total number of models doesn't count, or a connection would move while an admin adds models to it.
    """
    role_models = set(agent.role_models.values())
    models_in_use = Counter(e.connection.prefix for e in agent.available_models if e.model_id in role_models)
    return sorted(
        agent.connections, key=lambda c: (not c.enabled, -models_in_use[c.prefix], c.name.casefold(), c.prefix)
    )


def _by_price(entry: AvailableModelEntry) -> tuple[bool, Decimal, Decimal, str, str]:
    """Sorts the cheapest model first and those without a known price last. Variants of a model stay together."""
    price = (entry.catalog.price if entry.catalog is not None else None) or list_token_price(entry.origin)
    name = entry.name.casefold()
    if price is None:
        return True, Decimal(0), Decimal(0), name, entry.model_id
    return False, price.input, price.output or Decimal(0), name, entry.model_id


def ordered_models(agent: AgentConfig, entries: Iterable[AvailableModelEntry]) -> list[AvailableModelEntry]:
    """*entries* in the order that every list of models shows: by connection, then by price."""
    position = {connection.prefix: index for index, connection in enumerate(ordered_connections(agent))}
    return sorted(entries, key=lambda entry: (position[entry.connection.prefix], *_by_price(entry)))


def listed_names(entries: Iterable[AvailableModelEntry], prefix: str) -> set[str]:
    """The models of the connection *prefix* that its provider has listed so far, by the provider's names."""
    return {entry.name for entry in entries if entry.connection.prefix == prefix and entry.catalog is not None}


def _completed(listed: CatalogModel, known: CatalogModel | None) -> CatalogModel:
    """*listed* with what was *known* wherever it says nothing."""
    if known is None:
        return listed
    said = {field: value for field in CatalogModel.model_fields if (value := getattr(listed, field)) is not None}
    return known.model_copy(update=said)


def with_catalog(
    entries: Iterable[AvailableModelEntry], prefix: str, listing: Listing, *, listed_before: Collection[str]
) -> list[AvailableModelEntry]:
    """*entries* with what the *listing* of the connection *prefix* says. A model that isn't listed keeps its record,
    and one that isn't loaded keeps what the listing leaves out, such as its context window.

    Only the models in *listed_before*, the ``listed_names()`` from before the listing was requested, can be gone. One
    that was added while the provider answered comes from a newer listing.
    """
    listed = {model.name: model for model in listing.models}
    # A proxy can answer with an empty list before it has loaded its models.
    complete = listing.complete and bool(listed)

    def updated(entry: AvailableModelEntry) -> AvailableModelEntry:
        if entry.connection.prefix != prefix:
            return entry
        if (model := listed.get(entry.name)) is not None:
            catalog = _completed(model, entry.catalog) if entry.name in listing.not_loaded else model
            return entry.model_copy(update={"catalog": catalog, "gone": False})
        # Providers also accept names that they never list, such as aliases or what a proxy's wildcard route matches.
        return entry.model_copy(update={"gone": True}) if complete and entry.name in listed_before else entry

    return [updated(entry) for entry in entries]

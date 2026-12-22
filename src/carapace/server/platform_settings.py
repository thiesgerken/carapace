from __future__ import annotations

from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, ValidationError, field_validator
from pydantic_ai.exceptions import UserError

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..llm import ModelFactory, make_model_factory
from ..model_catalog import CatalogError, CatalogModel, TokenPrice
from ..models.config import (
    SELF_HOSTED_CONNECTION_TYPES,
    AgentConfig,
    AvailableModelEntry,
    CompactionConfig,
    Config,
    ConnectionSync,
    ConnectionType,
    ModelConnection,
    ModelOrigin,
    OpenAIApi,
    Secret,
    agent_available_model_entries,
)
from ..models.session import SessionBudget
from .auth import require
from .catalog_sync import sync_connection
from .model_catalogs import (
    Listing,
    estimated_price,
    fetch_connection_catalog,
    has_catalog,
    listed_names,
    with_catalog,
)
from .platform_config import store_agent_config
from .state import server_module

server = server_module()
router = APIRouter()

# The size of the ID column. SQLite doesn't enforce it, PostgreSQL does.
_MAX_MODEL_ID_LENGTH = 256


class PlatformSettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlatformDefaultModels(PlatformSettingsModel):
    agent: str
    sentinel: str
    title: str
    compaction: str | None  # None -> fall back to the title model
    memory_low: str | None  # None -> sentinel model
    memory_high: str | None  # None -> agent model

    @field_validator("compaction", "memory_low", "memory_high", mode="before")
    @classmethod
    def _normalize_optional_model(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


class PublicSecret(PlatformSettingsModel):
    source: Literal["raw", "env", "file"] | None = None
    value: str | None = None
    configured: bool = False


class PublicPlatformModelEntry(PlatformSettingsModel):
    id: str
    name: str
    max_input_tokens: int | None = None
    compaction_threshold_tokens: int | None = None
    thinking: bool | Literal["minimal", "low", "medium", "high", "xhigh"] | None = None
    thinking_budget_tokens: int | None = None
    vision: bool | None = None
    enabled: bool = True
    # What the provider says, which applies to the settings above that are None.
    catalog: CatalogModel | None
    # See estimated_price().
    estimated_price: TokenPrice | None
    # The provider no longer lists it, so users can't select it any more.
    gone: bool


class SubscriptionUsers(PlatformSettingsModel):
    """Who can use the models of a connection to which every user signs in on their own."""

    connected: list[str]
    total: int


class PublicPlatformConnection(PlatformSettingsModel):
    prefix: str
    type: ConnectionType
    name: str
    base_url: str | None
    api: OpenAIApi | None
    # The pydantic-ai provider that serves the models, as in GET /api/models.
    provider: str
    api_key: PublicSecret
    enabled: bool
    # None unless users sign in on their own.
    users: SubscriptionUsers | None
    # Whether the provider lists its models. New ones can only be picked from that list then.
    has_catalog: bool
    # None until the first sync, and for providers that don't list their models.
    sync: ConnectionSync | None
    models: list[PublicPlatformModelEntry]


class PlatformCompaction(PlatformSettingsModel):
    """Compaction tuning exposed in the admin UI (mirrors ``agent.compaction``)."""

    keep_turns: int = Field(ge=1)
    verbatim_tool_turns: int = Field(ge=0)
    tool_output_floor_tokens: int = Field(ge=1)


class PlatformDefaults(PlatformSettingsModel):
    default_models: PlatformDefaultModels
    default_budget: SessionBudget
    compaction: PlatformCompaction


class OfferedModel(CatalogModel):
    # See estimated_price().
    estimated_price: TokenPrice | None


class ConnectionCatalog(PlatformSettingsModel):
    models: list[OfferedModel]


class PlatformCatalog(PlatformSettingsModel):
    connections: list[PublicPlatformConnection]


class AddedConnectionCatalog(PlatformCatalog):
    # Read to check the new connection. Clients go on with it, because some providers take seconds to list their models.
    # None if there was nothing to check.
    offered: list[OfferedModel] | None


def _strip_to_none(value: object) -> object:
    return value.strip() or None if isinstance(value, str) else value


OptionalText = Annotated[str | None, BeforeValidator(_strip_to_none)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class PlatformSecretInput(PlatformSettingsModel):
    source: Literal["raw", "env", "file"] | None = None
    value: OptionalText = Field(default=None, repr=False)


class ConnectionSettingsInput(PlatformSettingsModel):
    """What an admin can change about a connection."""

    type: ConnectionType
    name: Text
    base_url: OptionalText = None
    api: OpenAIApi | None = None
    # None keeps the stored credential.
    api_key: PlatformSecretInput | None = None
    enabled: bool = True

    @property
    def keeps_stored_key(self) -> bool:
        return self.api_key is None or (self.api_key.source == "raw" and self.api_key.value is None)


class NewConnectionInput(ConnectionSettingsInput):
    prefix: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$", max_length=64)]


class ModelSettingsInput(PlatformSettingsModel):
    """What an admin can change about a model. None follows the provider.

    The rest is fixed: usage is stored per ID and priced by the model behind it.
    """

    max_input_tokens: int | None = Field(default=None, ge=1)
    compaction_threshold_tokens: int | None = Field(default=None, ge=1)
    thinking: bool | Literal["minimal", "low", "medium", "high", "xhigh"] | None = None
    thinking_budget_tokens: int | None = Field(default=None, ge=0)
    vision: bool | None = None
    enabled: bool = True


class NewModelInput(ModelSettingsInput):
    name: Text
    # Ends the ID of a variant: a further model on the same provider model, with settings of its own.
    id_suffix: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$", max_length=64)] | None = None


class NewModelsInput(PlatformSettingsModel):
    # The connection's prefix.
    connection: str
    models: list[NewModelInput] = Field(min_length=1)


def _public_secret(secret: Secret | None) -> PublicSecret:
    if secret is None:
        return PublicSecret()
    if secret.raw is not None:
        return PublicSecret(source="raw", configured=True)
    if secret.env is not None:
        return PublicSecret(source="env", value=secret.env, configured=True)
    if secret.file is not None:
        return PublicSecret(source="file", value=secret.file, configured=True)
    return PublicSecret()


def _public_model_entry(entry: AvailableModelEntry) -> PublicPlatformModelEntry:
    return PublicPlatformModelEntry(
        id=entry.model_id,
        name=entry.name,
        max_input_tokens=entry.max_input_tokens,
        compaction_threshold_tokens=entry.compaction_threshold_tokens,
        thinking=entry.thinking,
        thinking_budget_tokens=entry.thinking_budget_tokens,
        vision=entry.vision,
        enabled=entry.enabled,
        catalog=entry.catalog,
        estimated_price=estimated_price(entry.origin, entry.catalog),
        gone=entry.gone,
    )


def _by_price(model: PublicPlatformModelEntry) -> tuple[bool, Decimal, Decimal, str, str]:
    """Sorts the cheapest model first and those without a known price last. Variants of a model stay together."""
    price = (model.catalog.price if model.catalog is not None else None) or model.estimated_price
    name = model.name.casefold()
    if price is None:
        return True, Decimal(0), Decimal(0), name, model.id
    return False, price.input, price.output or Decimal(0), name, model.id


def _subscription_users() -> SubscriptionUsers:
    return SubscriptionUsers(connected=server._codex_accounts.connected_users(), total=len(server._enabled_usernames()))


def _defaults_response() -> PlatformDefaults:
    agent = server._config.agent
    return PlatformDefaults(
        default_models=PlatformDefaultModels(
            agent=agent.model,
            sentinel=agent.sentinel_model,
            title=agent.title_model,
            compaction=agent.compaction_model,
            memory_low=agent.memory_low_model,
            memory_high=agent.memory_high_model,
        ),
        default_budget=agent.default_session_budget,
        compaction=PlatformCompaction.model_validate(agent.compaction.model_dump(mode="json")),
    )


def _catalog_response() -> PlatformCatalog:
    agent = server._config.agent
    entries = agent_available_model_entries(agent)
    syncs = server._platform_store.load_syncs()
    role_models = set(agent.role_models.values())
    models_in_use = Counter(entry.connection.prefix for entry in entries if entry.model_id in role_models)
    # What the instance runs on comes first, and what is disabled last. The total number of models doesn't count, or a
    # connection would move while an admin adds models to it.
    ordered = sorted(
        agent.connections, key=lambda c: (not c.enabled, -models_in_use[c.prefix], c.name.casefold(), c.prefix)
    )
    return PlatformCatalog(
        connections=[
            PublicPlatformConnection(
                prefix=connection.prefix,
                type=connection.type,
                name=connection.name,
                base_url=connection.base_url,
                api=connection.api,
                provider=connection.provider,
                api_key=_public_secret(connection.api_key),
                enabled=connection.enabled,
                users=_subscription_users() if connection.type is ConnectionType.chatgpt else None,
                has_catalog=has_catalog(connection),
                sync=syncs.get(connection.prefix),
                models=sorted(
                    (_public_model_entry(e) for e in entries if e.connection.prefix == connection.prefix), key=_by_price
                ),
            )
            for connection in ordered
        ]
    )


def _secret_from_input(secret: PlatformSecretInput | None, existing: Secret | None) -> Secret | None:
    if secret is None:
        return existing.model_copy(deep=True) if existing is not None else None
    if secret.source is None:
        return None
    if secret.source == "raw":
        if secret.value is not None:
            return Secret(raw=secret.value)
        if existing is not None and existing.raw is not None:
            return existing.model_copy(deep=True)
        raise HTTPException(status_code=400, detail="Raw API key value is required for new raw secrets")
    if secret.value is None:
        raise HTTPException(status_code=400, detail=f"{secret.source} API key value is required")
    if secret.source == "env":
        return Secret(env=secret.value)
    return Secret(file=secret.value)


def _error_detail(exc: ValueError | UserError) -> str:
    if isinstance(exc, ValidationError):
        # str(exc) also prints the rejected input, i.e. the whole agent config.
        return "; ".join(error["msg"].removeprefix("Value error, ") for error in exc.errors())
    return str(exc)


@contextmanager
def _rejecting_invalid_settings() -> Generator[None]:
    try:
        yield
    except (ValueError, UserError) as exc:
        raise HTTPException(status_code=422, detail=_error_detail(exc)) from exc


def _entry_from_input(
    model_id: str, name: str, settings: ModelSettingsInput, connection: ModelConnection, catalog: CatalogModel | None
) -> AvailableModelEntry:
    try:
        entry = AvailableModelEntry(
            id=model_id,
            connection=connection,
            name=name,
            catalog=catalog,
            **settings.model_dump(exclude={"name", "id_suffix"}),
        )
        window = entry.context_window
        if entry.compaction_threshold_tokens is not None and entry.compaction_threshold_tokens >= window:
            raise ValueError(
                f"compaction_threshold_tokens must be below the context window ({window:,} tokens; "
                + "set max_input_tokens for a larger one)"
            )
        return entry
    except ValueError as exc:
        raise ValueError(f"model {model_id!r}: {_error_detail(exc)}") from exc


def _stored_connection(prefix: str) -> ModelConnection:
    for connection in server._config.agent.connections:
        if connection.prefix == prefix:
            return connection
    raise HTTPException(status_code=404, detail=f"There is no connection with the prefix {prefix!r}.")


def _check_is_enabled(connection: ModelConnection) -> None:
    if not connection.enabled:
        raise HTTPException(status_code=422, detail=f"{connection.name} is disabled. Enable it first.")


def _check_prefix_is_free(prefix: str) -> None:
    for connection in server._config.agent.connections:
        if connection.prefix == prefix:
            raise ValueError(f"The prefix {prefix!r} is already used by the connection {connection.name!r}.")


def _stored_model(model_id: str) -> AvailableModelEntry:
    for entry in server._config.agent.available_models:
        if entry.model_id == model_id:
            return entry
    raise HTTPException(status_code=404, detail=f"There is no model {model_id!r} in the catalog.")


def _models_of(connection: ModelConnection) -> dict[str, AvailableModelEntry]:
    """The models of *connection* by the provider's name. Variants share one, and with it what the provider says."""
    entries = server._config.agent.available_models
    return {entry.name: entry for entry in entries if entry.connection.prefix == connection.prefix}


async def _fetch_catalog(connection: ModelConnection) -> Listing:
    try:
        return await fetch_connection_catalog(connection, server._codex_accounts)
    except CatalogError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _offered_models(connection: ModelConnection, listing: Listing) -> list[OfferedModel]:
    return [
        OfferedModel(
            **dict(model),
            estimated_price=estimated_price(ModelOrigin(provider=connection.provider, name=model.name), model),
        )
        for model in listing.models
    ]


def _check_base_url(base_url: str) -> None:
    if not (base_url.startswith(("http://", "https://")) and urlsplit(base_url).hostname):
        raise ValueError("The base URL must start with http:// or https:// and name a host.")
    if "@" in urlsplit(base_url).netloc:
        raise ValueError("The base URL must not contain a user name or password.")


def _server_of(base_url: str | None) -> tuple[str, str] | None:
    """Scheme, and host with port as written. The user name and password that migrated URLs can have don't count."""
    if base_url is None:
        return None
    url = urlsplit(base_url)
    return url.scheme, url.netloc.rpartition("@")[2].lower()


def _connection_from_input(
    body: ConnectionSettingsInput, *, prefix: str, stored: ModelConnection | None
) -> ModelConnection:
    if body.base_url is not None:
        _check_base_url(body.base_url)
    # Nobody can read a stored key, so whoever changes the server may not know which key would go there.
    if (
        stored is not None
        and stored.api_key is not None
        and body.keeps_stored_key
        and _server_of(body.base_url) != _server_of(stored.base_url)
    ):
        raise ValueError("The base URL points to another server than before. Enter the API key for it.")
    return ModelConnection(
        prefix=prefix,
        type=body.type,
        name=body.name,
        base_url=body.base_url,
        api=body.api,
        other_provider=stored.other_provider if stored is not None else None,
        api_key=_secret_from_input(body.api_key, stored.api_key if stored is not None else None),
        enabled=body.enabled,
    )


def _runtime_model_factory(config: Config, *, user: str) -> ModelFactory:
    """Build the factory for *config* and check its default models construct.

    Built for the requesting admin because models are per user; construction does no credential
    I/O, so a ChatGPT subscription default validates even if that admin never connected one.
    """
    model_factory = make_model_factory(config, server._codex_accounts.provider_for)
    model_factory(config.agent.model, user=user)
    model_factory(config.agent.sentinel_model, user=user)
    model_factory(config.agent.title_model, user=user)
    return model_factory


def _change_agent_config(changes: dict[str, object], *, user: str) -> None:
    """Validate *changes* on top of the running agent config, then persist and apply the result."""
    with _rejecting_invalid_settings():
        # Not model_copy(update=...), which would skip the check of the role models against the catalog.
        agent = AgentConfig.model_validate(dict(server._config.agent) | changes)
        config = server._config.model_copy(update={"agent": agent})
        model_factory = _runtime_model_factory(config, user=user)
    store_agent_config(agent, model_factory=model_factory)


@router.get("/admin/platform/defaults")
async def get_platform_defaults(
    _admin: Annotated[object, Depends(require(Scope.admin, Access.read))],
) -> PlatformDefaults:
    return _defaults_response()


@router.put("/admin/platform/defaults")
async def update_platform_defaults(
    body: PlatformDefaults,
    admin: Annotated[UserIdentity, Depends(require(Scope.admin, Access.write))],
) -> PlatformDefaults:
    """Replace the role models, the default budget and the compaction settings."""
    _change_agent_config(
        {
            "model": body.default_models.agent,
            "sentinel_model": body.default_models.sentinel,
            "title_model": body.default_models.title,
            "compaction_model": body.default_models.compaction,
            "memory_low_model": body.default_models.memory_low,
            "memory_high_model": body.default_models.memory_high,
            "default_session_budget": body.default_budget,
            "compaction": CompactionConfig.model_validate(body.compaction.model_dump(mode="json")),
        },
        user=admin.username,
    )
    return _defaults_response()


@router.get("/admin/platform/models")
async def get_platform_models(
    _admin: Annotated[object, Depends(require(Scope.admin, Access.read))],
) -> PlatformCatalog:
    """The connections, each with its models."""
    return _catalog_response()


@router.post("/admin/platform/models", status_code=201)
async def add_platform_models(
    body: NewModelsInput,
    admin: Annotated[UserIdentity, Depends(require(Scope.admin, Access.write))],
) -> PlatformCatalog:
    """Add models to a connection, all of them or none. If the provider lists its models, only those it offers."""
    connection = _stored_connection(body.connection)
    _check_is_enabled(connection)
    listed_before = listed_names(server._config.agent.available_models, connection.prefix)
    # Knows nothing, so it changes nothing.
    listing = Listing([], complete=False)
    if has_catalog(connection) and not {model.name for model in body.models} <= _models_of(connection).keys():
        listing = await _fetch_catalog(connection)
        if _stored_connection(body.connection) != connection:
            raise HTTPException(status_code=409, detail=f"{connection.name} was changed meanwhile. Try again.")
    # From here on nothing may await, or a change by another admin in between would be lost.
    entries = with_catalog(
        server._config.agent.available_models, connection.prefix, listing, listed_before=listed_before
    )
    known = {entry.name: entry for entry in entries if entry.connection.prefix == connection.prefix}
    # A model that is in use already has the listing's record, completed with what was known before.
    records = {m.name: m for m in listing.models} | {name: entry.catalog for name, entry in known.items()}
    catalog = {entry.model_id: entry for entry in entries}
    with _rejecting_invalid_settings():
        for model in body.models:
            if has_catalog(connection) and model.name not in records:
                raise ValueError(f"model {model.name!r}: {connection.name} does not offer it.")
            suffix = f"-{model.id_suffix}" if model.id_suffix else ""
            model_id = f"{connection.prefix}:{model.name}{suffix}"
            if len(model_id) > _MAX_MODEL_ID_LENGTH:
                raise ValueError(f"model {model_id!r}: Its ID is longer than {_MAX_MODEL_ID_LENGTH} characters.")
            # The ID of a migrated model can differ from its name, so this can be the ID of another provider model.
            if model_id in catalog:
                raise ValueError(f"model {model_id!r}: This ID already belongs to {catalog[model_id].name!r}.")
            added = _entry_from_input(model_id, model.name, model, connection, records.get(model.name))
            added.gone = model.name in known and known[model.name].gone
            catalog[model_id] = added
    _change_agent_config({"available_models": list(catalog.values())}, user=admin.username)
    return _catalog_response()


@router.put("/admin/platform/models/{model_id:path}")
async def update_platform_model(
    model_id: str,
    body: ModelSettingsInput,
    admin: Annotated[UserIdentity, Depends(require(Scope.admin, Access.write))],
) -> PlatformCatalog:
    """Replace the settings of a model."""
    stored = _stored_model(model_id)
    with _rejecting_invalid_settings():
        changed = _entry_from_input(model_id, stored.name, body, stored.connection, stored.catalog)
        changed.gone = stored.gone
    entries = server._config.agent.available_models
    _change_agent_config(
        {"available_models": [changed if entry.model_id == model_id else entry for entry in entries]},
        user=admin.username,
    )
    return _catalog_response()


@router.delete("/admin/platform/models/{model_id:path}")
async def remove_platform_model(
    model_id: str,
    admin: Annotated[UserIdentity, Depends(require(Scope.admin, Access.write))],
) -> PlatformCatalog:
    """Remove a model, unless a role uses it."""
    _stored_model(model_id)
    entries = server._config.agent.available_models
    _change_agent_config(
        {"available_models": [entry for entry in entries if entry.model_id != model_id]}, user=admin.username
    )
    return _catalog_response()


@router.post("/admin/platform/connections", status_code=201)
async def add_platform_connection(
    body: NewConnectionInput,
    admin: Annotated[UserIdentity, Depends(require(Scope.admin, Access.write))],
) -> AddedConnectionCatalog:
    """Add a connection. If the provider lists its models, the URL and the key have to work."""
    with _rejecting_invalid_settings():
        if body.type is ConnectionType.other:
            raise ValueError("Connections of this type cannot be added.")
        _check_prefix_is_free(body.prefix)
        added = _connection_from_input(body, prefix=body.prefix, stored=None)
    # A ChatGPT connection has nothing to get wrong, and the first user may connect a subscription only later.
    checked = has_catalog(added) and added.enabled and added.type is not ConnectionType.chatgpt
    offered = _offered_models(added, await _fetch_catalog(added)) if checked else None
    with _rejecting_invalid_settings():
        # Again, because another admin can have taken it while the provider answered.
        _check_prefix_is_free(added.prefix)
    _change_agent_config({"connections": [*server._config.agent.connections, added]}, user=admin.username)
    if checked:
        server._platform_store.record_sync(added.prefix, error=None)
    return AddedConnectionCatalog(connections=_catalog_response().connections, offered=offered)


@router.get("/admin/platform/connections/{prefix:path}/catalog")
async def get_connection_catalog(
    prefix: str,
    _admin: Annotated[object, Depends(require(Scope.admin, Access.read))],
) -> ConnectionCatalog:
    """The models that the provider offers right now."""
    connection = _stored_connection(prefix)
    return ConnectionCatalog(models=_offered_models(connection, await _fetch_catalog(connection)))


@router.post("/admin/platform/connections/{prefix:path}/sync")
async def sync_platform_connection(
    prefix: str,
    _admin: Annotated[object, Depends(require(Scope.admin, Access.write))],
) -> PlatformCatalog:
    """Sync the models of a connection with its provider now. ``sync`` in the answer says how it went."""
    connection = _stored_connection(prefix)
    if not has_catalog(connection):
        raise HTTPException(status_code=422, detail=f"{connection.name} does not list its models.")
    _check_is_enabled(connection)
    await sync_connection(connection)
    return _catalog_response()


@router.put("/admin/platform/connections/{prefix:path}")
async def update_platform_connection(
    prefix: str,
    body: ConnectionSettingsInput,
    admin: Annotated[UserIdentity, Depends(require(Scope.admin, Access.write))],
) -> PlatformCatalog:
    """Change a connection for all its models."""
    stored = _stored_connection(prefix)
    with _rejecting_invalid_settings():
        if body.type != stored.type and not {body.type, stored.type} <= SELF_HOSTED_CONNECTION_TYPES:
            raise ValueError("The type of a connection cannot be changed.")
        changed = _connection_from_input(body, prefix=prefix, stored=stored)
    agent = server._config.agent
    _change_agent_config(
        {
            "connections": [changed if c.prefix == prefix else c for c in agent.connections],
            "available_models": [
                entry.model_copy(update={"connection": changed}) if entry.connection.prefix == prefix else entry
                for entry in agent.available_models
            ],
        },
        user=admin.username,
    )
    if has_catalog(changed):
        await sync_connection(changed)
    return _catalog_response()


@router.delete("/admin/platform/connections/{prefix:path}")
async def remove_platform_connection(
    prefix: str,
    admin: Annotated[UserIdentity, Depends(require(Scope.admin, Access.write))],
) -> PlatformCatalog:
    """Remove a connection together with its models, unless a role uses one of them."""
    _stored_connection(prefix)
    agent = server._config.agent
    _change_agent_config(
        {
            "connections": [c for c in agent.connections if c.prefix != prefix],
            "available_models": [entry for entry in agent.available_models if entry.connection.prefix != prefix],
        },
        user=admin.username,
    )
    return _catalog_response()

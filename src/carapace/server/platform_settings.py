from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from pydantic_ai.exceptions import UserError

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..llm import ModelFactory, make_model_factory
from ..models.config import (
    OPENAI_COMPATIBLE_PROVIDERS,
    PROVIDERS_WITH_MODEL_API_KEYS,
    AgentConfig,
    AvailableModelEntry,
    CompactionConfig,
    Config,
    Secret,
    agent_available_model_entries,
)
from ..models.session import SessionBudget
from .auth import require
from .state import server_module

server = server_module()
router = APIRouter()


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


class PublicModelSecret(PlatformSettingsModel):
    source: Literal["raw", "env", "file"] | None = None
    value: str | None = None
    configured: bool = False


class PublicPlatformModelEntry(PlatformSettingsModel):
    id: str
    provider: str
    name: str
    max_input_tokens: int | None = None
    compaction_threshold_tokens: int | None = None
    thinking: bool | Literal["minimal", "low", "medium", "high", "xhigh"] | None = None
    thinking_budget_tokens: int | None = None
    base_url: str | None = None
    vision: bool = False
    enabled: bool = True
    api_key: PublicModelSecret = PublicModelSecret()


class PlatformCompaction(PlatformSettingsModel):
    """Compaction tuning exposed in the admin UI (mirrors ``agent.compaction``)."""

    keep_turns: int = Field(ge=1)
    verbatim_tool_turns: int = Field(ge=0)
    tool_output_floor_tokens: int = Field(ge=1)


class PlatformDefaults(PlatformSettingsModel):
    default_models: PlatformDefaultModels
    default_budget: SessionBudget
    compaction: PlatformCompaction


class PlatformModels(PlatformSettingsModel):
    models: list[PublicPlatformModelEntry]


class PlatformSecretInput(PlatformSettingsModel):
    source: Literal["raw", "env", "file"] | None = None
    value: str | None = None

    @field_validator("value", mode="before")
    @classmethod
    def _normalize_value(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


class PlatformModelEntryInput(PlatformSettingsModel):
    provider: str
    name: str
    id: str | None = None
    max_input_tokens: int | None = Field(default=None, ge=1)
    compaction_threshold_tokens: int | None = Field(default=None, ge=1)
    thinking: bool | Literal["minimal", "low", "medium", "high", "xhigh"] | None = None
    thinking_budget_tokens: int | None = Field(default=None, ge=0)
    base_url: str | None = None
    vision: bool = False
    enabled: bool = True
    api_key: PlatformSecretInput | None = None

    @field_validator("provider", "name", "id", "base_url", mode="before")
    @classmethod
    def _normalize_string(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def _validate_required_strings(self) -> PlatformModelEntryInput:
        if not self.provider:
            raise ValueError("model provider is required")
        if not self.name:
            raise ValueError("model name is required")
        return self

    @property
    def model_id(self) -> str:
        return self.id if self.id is not None else f"{self.provider}:{self.name}"


class PlatformModelsInput(PlatformSettingsModel):
    models: list[PlatformModelEntryInput]


def _public_secret(secret: Secret | None) -> PublicModelSecret:
    if secret is None:
        return PublicModelSecret()
    if secret.raw is not None:
        return PublicModelSecret(source="raw", configured=True)
    if secret.env is not None:
        return PublicModelSecret(source="env", value=secret.env, configured=True)
    if secret.file is not None:
        return PublicModelSecret(source="file", value=secret.file, configured=True)
    return PublicModelSecret()


def _public_model_entry(entry: AvailableModelEntry) -> PublicPlatformModelEntry:
    return PublicPlatformModelEntry(
        id=entry.model_id,
        provider=entry.provider,
        name=entry.name,
        max_input_tokens=entry.max_input_tokens,
        compaction_threshold_tokens=entry.compaction_threshold_tokens,
        thinking=entry.thinking,
        thinking_budget_tokens=entry.thinking_budget_tokens,
        base_url=entry.base_url,
        vision=entry.vision,
        enabled=entry.enabled,
        api_key=_public_secret(entry.api_key),
    )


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


def _models_response() -> PlatformModels:
    return PlatformModels(
        models=[_public_model_entry(entry) for entry in agent_available_model_entries(server._config.agent)]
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


def _openai_compatible_provider(provider: str) -> bool:
    return provider in OPENAI_COMPATIBLE_PROVIDERS


def _provider_supports_api_key(provider: str) -> bool:
    return provider in PROVIDERS_WITH_MODEL_API_KEYS


def _entry_from_input(model: PlatformModelEntryInput, stored: AvailableModelEntry | None) -> AvailableModelEntry:
    openai_compatible = _openai_compatible_provider(model.provider)
    return AvailableModelEntry(
        provider=model.provider,
        name=model.name,
        id=model.id,
        max_input_tokens=model.max_input_tokens,
        compaction_threshold_tokens=model.compaction_threshold_tokens,
        thinking=model.thinking,
        thinking_budget_tokens=model.thinking_budget_tokens if openai_compatible else None,
        base_url=model.base_url if openai_compatible else None,
        vision=model.vision,
        enabled=model.enabled,
        api_key=(
            _secret_from_input(model.api_key, stored.api_key if stored is not None else None)
            if _provider_supports_api_key(model.provider)
            else None
        ),
    )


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


def _catalog_from_input(
    models: list[PlatformModelEntryInput], existing: list[AvailableModelEntry]
) -> list[AvailableModelEntry]:
    existing_by_id = {entry.model_id: entry for entry in existing}
    entries = []
    for model in models:
        try:
            entries.append(_entry_from_input(model, existing_by_id.get(model.model_id)))
        except ValidationError as exc:
            raise ValueError(f"model {model.model_id!r}: {_error_detail(exc)}") from exc
    return entries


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


def _apply_runtime_config(config: Config, *, model_factory: ModelFactory) -> None:
    server.__dict__["_config"] = config
    server.__dict__["_model_factory"] = model_factory
    server._engine.apply_platform_model_config(config, model_factory=model_factory)


def _change_agent_config(changes: dict[str, object], *, user: str) -> None:
    """Validate *changes* on top of the running agent config, then persist and apply the result."""
    with _rejecting_invalid_settings():
        # Not model_copy(update=...), which would skip the check of the role models against the catalog.
        agent = AgentConfig.model_validate(dict(server._config.agent) | changes)
        config = server._config.model_copy(update={"agent": agent})
        model_factory = _runtime_model_factory(config, user=user)
    # Defaults and catalog are stored together even though only one of them changed: with one of them missing in
    # the database, a release with other built-in values could no longer start on the stored half.
    server._platform_store.save_agent_config(agent)
    _apply_runtime_config(config, model_factory=model_factory)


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
) -> PlatformModels:
    return _models_response()


@router.put("/admin/platform/models")
async def update_platform_models(
    body: PlatformModelsInput,
    admin: Annotated[UserIdentity, Depends(require(Scope.admin, Access.write))],
) -> PlatformModels:
    """Replace the model catalog."""
    with _rejecting_invalid_settings():
        catalog = _catalog_from_input(body.models, agent_available_model_entries(server._config.agent))
    _change_agent_config({"available_models": catalog}, user=admin.username)
    return _models_response()

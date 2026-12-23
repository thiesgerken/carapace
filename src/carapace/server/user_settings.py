from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..api_keys import Access, Scope
from ..auth import AuthStore, UserIdentity, normalize_username
from ..credentials.registry import file_backend_disabled_message, file_credential_backend_allowed_from_env
from ..memory.models import ModelRole
from ..models.credentials import (
    BitwardenCredentialBackendConfig,
    CredentialsConfig,
    FileCredentialBackendConfig,
)
from ..models.session import SessionBudget
from ..models.user import UserConfig, UserDefaultModelsConfig, UserGitConfig, UserMemoryConfig, validate_timezone
from ..user_defaults import DefaultModel, effective_memory_model, session_default_model
from .auth import require
from .meta import SelectableModel, selectable_models
from .state import server_module

server = server_module()
router = APIRouter()


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# Code points that extend the preceding emoji rather than starting a new one: zero-width
# joiner, the variation selectors, the keycap mark and the skin tone modifiers.
_EMOJI_ZWJ = 0x200D
_EMOJI_EXTENDERS = frozenset({_EMOJI_ZWJ, 0xFE0E, 0xFE0F, 0x20E3}) | frozenset(range(0x1F3FB, 0x1F400))
# Flags are a pair of regional indicators, so the second one continues the first.
_EMOJI_REGIONAL = frozenset(range(0x1F1E6, 0x1F200))
# Long enough for the deepest sequences (a four-person family with skin tones), short
# enough that padding the value with joiners cannot grow it without bound.
MAX_AGENT_ICON_LENGTH = 16


def _emoji_count(value: str) -> int:
    """Number of separate emoji in a string, counting a ZWJ sequence or flag as one."""
    count = 0
    joined = False
    after_regional = False
    for char in value:
        code = ord(char)
        if code in _EMOJI_EXTENDERS:
            joined = code == _EMOJI_ZWJ
            after_regional = False
            continue
        if joined:
            joined = False
            after_regional = False
            continue
        if after_regional and code in _EMOJI_REGIONAL:
            after_regional = False
            continue
        after_regional = code in _EMOJI_REGIONAL
        count += 1
    return count


class UserSettingsCapabilities(SettingsModel):
    file_credential_backend: bool = False


class ServerDefaultModels(SettingsModel):
    agent: str
    sentinel: str
    title: str
    # Effective platform defaults, fallbacks already applied.
    memory_low: str
    memory_high: str


class EffectiveDefaultModels(SettingsModel):
    """What applies where nothing is selected: the user's own default of each role, or else the platform's."""

    agent: DefaultModel
    sentinel: DefaultModel
    title: DefaultModel
    compaction: DefaultModel
    memory_low: DefaultModel
    memory_high: DefaultModel


class ServerDefaults(SettingsModel):
    models: ServerDefaultModels
    budget: SessionBudget
    memory_prompt_budget_tokens: int


class PublicBasicAuth(SettingsModel):
    username: str
    password_set: bool = False


class PublicFileCredentialBackend(SettingsModel):
    type: str = "file"
    path: str = ""
    expose: list[str] = []
    hide: list[str] = []


class PublicBitwardenCredentialBackend(SettingsModel):
    type: str = "bitwarden"
    url: str
    basic_auth: PublicBasicAuth | None = None
    expose: list[str] = []
    hide: list[str] = []


class PublicCredentialsSettings(SettingsModel):
    backends: dict[str, PublicFileCredentialBackend | PublicBitwardenCredentialBackend] = {}


class PublicGitSettings(SettingsModel):
    remote: str
    branch: str
    author: str
    token_set: bool = False


class PublicUserSettings(SettingsModel):
    agent_name: str = ""
    agent_icon: str = ""
    default_models: UserDefaultModelsConfig
    default_budget: SessionBudget
    timezone: str
    memory: UserMemoryConfig
    credentials: PublicCredentialsSettings
    git: PublicGitSettings


class UserSettingsResponse(SettingsModel):
    capabilities: UserSettingsCapabilities
    server_defaults: ServerDefaults
    effective_default_models: EffectiveDefaultModels
    available_models: list[SelectableModel]
    settings: PublicUserSettings


class GitSettingsPatch(SettingsModel):
    remote: str | None = None
    branch: str | None = None
    author: str | None = None
    token: str | None = Field(default=None, repr=False)
    clear_token: bool = False

    @field_validator("remote", "branch", "author", "token")
    @classmethod
    def _normalize_string(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator("token", mode="after")
    @classmethod
    def _validate_token(cls, value: str | None) -> str | None:
        # It goes into an HTTP header and into Nix settings for the builder's fetches (FetchCredential).
        if value is not None and any(character.isspace() for character in value):
            raise ValueError("a token contains no whitespace")
        return value


class UserSettingsPatch(SettingsModel):
    agent_name: str | None = None
    agent_icon: str | None = None

    @field_validator("agent_icon", mode="after")
    @classmethod
    def _validate_agent_icon(cls, value: str | None) -> str | None:
        if value is None:
            return None
        icon = value.strip()
        # Rendered as a single icon, so text or several emoji would be stored only to be
        # silently replaced by the default. Whether the emoji is one the frontend bundles
        # an asset for is not checked here: that table lives with the frontend, and
        # mirroring it server-side would mean keeping the two in sync forever.
        if icon and (icon.isascii() or len(icon) > MAX_AGENT_ICON_LENGTH or _emoji_count(icon) != 1):
            raise ValueError(
                f"agent_icon must be a single non-ASCII symbol of at most {MAX_AGENT_ICON_LENGTH} code points"
            )
        return icon

    default_models: UserDefaultModelsConfig | None = None
    default_budget: SessionBudget | None = None
    timezone: str | None = None
    memory: UserMemoryConfig | None = None
    credentials: CredentialsConfig | None = None
    git: GitSettingsPatch | None = None

    @field_validator("timezone", mode="after")
    @classmethod
    def _validate_timezone(cls, value: str | None) -> str | None:
        return None if value is None else validate_timezone(value)

    @model_validator(mode="after")
    def _validate_nonempty_patch(self) -> UserSettingsPatch:
        if not self.model_fields_set:
            raise ValueError("settings patch must not be empty")
        return self


def _auth_store() -> AuthStore:
    store = getattr(server, "_auth_store", None)
    if isinstance(store, AuthStore):
        return store
    raise HTTPException(status_code=503, detail="Auth store is not initialized")


def _file_backend_allowed() -> bool:
    try:
        return file_credential_backend_allowed_from_env()
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _capabilities() -> UserSettingsCapabilities:
    return UserSettingsCapabilities(
        file_credential_backend=_file_backend_allowed(),
    )


def _public_credentials(config: CredentialsConfig) -> PublicCredentialsSettings:
    backends: dict[str, PublicFileCredentialBackend | PublicBitwardenCredentialBackend] = {}
    for name, backend in config.backends.items():
        if isinstance(backend, FileCredentialBackendConfig):
            backends[name] = PublicFileCredentialBackend(
                path=backend.path,
                expose=list(backend.expose),
                hide=list(backend.hide),
            )
            continue
        basic_auth = None
        if backend.basic_auth is not None:
            basic_auth = PublicBasicAuth(
                username=backend.basic_auth.username,
                password_set=backend.basic_auth.password is not None,
            )
        backends[name] = PublicBitwardenCredentialBackend(
            url=backend.url,
            basic_auth=basic_auth,
            expose=list(backend.expose),
            hide=list(backend.hide),
        )
    return PublicCredentialsSettings(backends=backends)


def _public_git(config: UserGitConfig) -> PublicGitSettings:
    return PublicGitSettings(
        remote=config.remote,
        branch=config.branch,
        author=config.author,
        token_set=config.token is not None,
    )


def _available_model_ids() -> set[str]:
    return {entry.model_id for entry in server._engine.enabled_model_entries}


def _validate_default_models(default_models: UserDefaultModelsConfig) -> None:
    available = _available_model_ids()
    for field_name in ("agent", "sentinel", "title", "memory_low", "memory_high"):
        model_id = getattr(default_models, field_name)
        if model_id is None:
            continue
        if model_id not in available:
            raise HTTPException(status_code=400, detail=f"Unknown {field_name} model: {model_id}")


def _assert_credentials_supported(existing: CredentialsConfig, credentials: CredentialsConfig) -> None:
    if _file_backend_allowed():
        return
    for name, backend in credentials.backends.items():
        existing_backend = existing.backends.get(name)
        unchanged_file_backend = (
            isinstance(existing_backend, FileCredentialBackendConfig) and existing_backend == backend
        )
        if isinstance(backend, FileCredentialBackendConfig) and not unchanged_file_backend:
            raise HTTPException(status_code=400, detail=file_backend_disabled_message(name))


def _credentials_with_preserved_backend_passwords(username: str, credentials: CredentialsConfig) -> CredentialsConfig:
    merged = credentials.model_copy(deep=True)
    existing_user = _auth_store().get_user(username)
    existing_credentials = existing_user.config.credentials if existing_user is not None else CredentialsConfig()

    for backend_name, backend in merged.backends.items():
        if not isinstance(backend, BitwardenCredentialBackendConfig) or backend.basic_auth is None:
            continue
        if backend.basic_auth.password is not None:
            continue
        existing_backend = existing_credentials.backends.get(backend_name)
        if isinstance(existing_backend, BitwardenCredentialBackendConfig) and existing_backend.basic_auth is not None:
            backend.basic_auth.password = existing_backend.basic_auth.password
        if backend.basic_auth.password is None:
            raise HTTPException(
                status_code=400,
                detail=f"basic_auth.password is required for credential backend {backend_name!r}",
            )
    return merged


async def _invalidate_user_credential_registry(username: str) -> None:
    registries = getattr(server, "_user_credential_registries", None)
    if not isinstance(registries, dict):
        return
    cached = registries.pop(normalize_username(username), None)
    if cached is None:
        return
    _, registry = cached
    await registry.close()


async def _reload_git_settings(username: str, config: UserGitConfig) -> None:
    runtime = getattr(server, "_knowledge_git_runtime", None)
    if runtime is None:
        raise HTTPException(status_code=503, detail="Git runtime is not initialized")
    try:
        await runtime.apply_user_config(username, config)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Knowledge Git settings reload failed")
        raise HTTPException(status_code=500, detail=f"Git settings reload failed: {exc}") from exc


async def _restore_git_settings(username: str, config: UserGitConfig) -> None:
    """Put the runtime back on the stored settings; the save's own error is the one to report."""
    try:
        await _reload_git_settings(username, config)
    except HTTPException as exc:
        logger.warning(f"Git settings runtime rollback failed: {exc.detail}")


def _effective_default_models(config: UserConfig) -> EffectiveDefaultModels:
    own = config.default_models
    return EffectiveDefaultModels(
        agent=session_default_model(server._config, config, "agent"),
        sentinel=session_default_model(server._config, config, "sentinel"),
        title=session_default_model(server._config, config, "title"),
        compaction=session_default_model(server._config, config, "compaction"),
        memory_low=DefaultModel(
            model=effective_memory_model(server._config, config, ModelRole.memory_low), own=own.memory_low is not None
        ),
        memory_high=DefaultModel(
            model=effective_memory_model(server._config, config, ModelRole.memory_high), own=own.memory_high is not None
        ),
    )


def _settings_response(username: str) -> UserSettingsResponse:
    user = _auth_store().get_user(username)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    config = user.config
    return UserSettingsResponse(
        capabilities=_capabilities(),
        server_defaults=ServerDefaults(
            models=ServerDefaultModels(
                agent=server._config.agent.model,
                sentinel=server._config.agent.sentinel_model,
                title=server._config.agent.title_model,
                memory_low=effective_memory_model(server._config, UserConfig(), ModelRole.memory_low),
                memory_high=effective_memory_model(server._config, UserConfig(), ModelRole.memory_high),
            ),
            budget=server._config.agent.default_session_budget,
            memory_prompt_budget_tokens=server._config.agent.memory_prompt_budget_tokens,
        ),
        effective_default_models=_effective_default_models(config),
        available_models=selectable_models(),
        settings=PublicUserSettings(
            agent_name=config.agent_name,
            agent_icon=config.agent_icon,
            default_models=config.default_models,
            default_budget=config.budgets,
            timezone=config.timezone,
            memory=config.memory,
            credentials=_public_credentials(config.credentials),
            git=_public_git(config.git),
        ),
    )


def _apply_git_patch(config: UserConfig, patch: GitSettingsPatch) -> None:
    git = config.git.model_copy(deep=True)
    fields = patch.model_fields_set
    if "remote" in fields:
        git.remote = patch.remote or ""
    if "branch" in fields:
        git.branch = patch.branch or "main"
    if "author" in fields:
        git.author = patch.author or "carapace <carapace@%h>"
    if patch.clear_token:
        git.token = None
    elif "token" in fields:
        git.token = patch.token
    config.git = UserGitConfig.model_validate(git.model_dump(mode="python"))


@router.get("/user/settings", response_model=UserSettingsResponse)
async def get_user_settings(
    user: Annotated[UserIdentity, Depends(require(Scope.preferences, Access.read))],
) -> UserSettingsResponse:
    return _settings_response(user.username)


@router.patch("/user/settings", response_model=UserSettingsResponse)
async def update_user_settings(
    body: UserSettingsPatch,
    user: Annotated[UserIdentity, Depends(require(Scope.preferences, Access.write))],
) -> UserSettingsResponse:
    stored_user = _auth_store().get_user(user.username)
    if stored_user is None:
        raise HTTPException(status_code=404, detail="User not found")

    original_config = stored_user.config
    next_config = original_config.model_copy(deep=True)

    if "agent_name" in body.model_fields_set:
        next_config.agent_name = (body.agent_name or "").strip()

    if "agent_icon" in body.model_fields_set:
        next_config.agent_icon = (body.agent_icon or "").strip()

    if "default_models" in body.model_fields_set:
        next_config.default_models = body.default_models or UserDefaultModelsConfig()
        _validate_default_models(next_config.default_models)

    if "default_budget" in body.model_fields_set:
        next_config.budgets = body.default_budget or SessionBudget()

    if body.timezone is not None:
        next_config.timezone = body.timezone

    if "memory" in body.model_fields_set:
        next_config.memory = body.memory or UserMemoryConfig()

    if "credentials" in body.model_fields_set:
        credentials = body.credentials or CredentialsConfig()
        # The settings page edits backends only; a save from there keeps the TTL the user set elsewhere.
        if "cache_ttl_seconds" not in credentials.model_fields_set:
            credentials.cache_ttl_seconds = original_config.credentials.cache_ttl_seconds
        _assert_credentials_supported(original_config.credentials, credentials)
        next_config.credentials = _credentials_with_preserved_backend_passwords(user.username, credentials)

    if body.git is not None:
        _apply_git_patch(next_config, body.git)

    credentials_changed = original_config.credentials != next_config.credentials
    git_changed = original_config.git != next_config.git

    if git_changed:
        try:
            await _reload_git_settings(user.username, next_config.git)
        except HTTPException:
            await _restore_git_settings(user.username, original_config.git)
            raise

    try:
        _auth_store().update_user(user.username, {"config": next_config})
    except ValueError as exc:
        if git_changed:
            await _restore_git_settings(user.username, original_config.git)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if original_config.default_models != next_config.default_models:
        server._engine.reset_user_models(user.username)

    if credentials_changed:
        await _invalidate_user_credential_registry(user.username)

    return _settings_response(user.username)

from __future__ import annotations

from typing import Annotated, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CredentialMetadata(BaseModel):
    """Vault credential metadata returned by backends and stored in session state."""

    vault_path: str
    name: str
    description: str = ""


CredentialEntryType = Literal["login", "secure_note", "card", "identity", "ssh_key"]


class CredentialEntry(CredentialMetadata):
    """A vault entry as the browser's credential picker shows it; ``None`` where the backend has no such field.

    Only the browser endpoints return it. The sandbox's listing and session state keep to ``CredentialMetadata``,
    so usernames, hosts and folders stay out of what the agent and the sentinel see.
    """

    backend: str
    type: CredentialEntryType | None = None
    username: str | None = None
    host: str | None = None
    folder: str | None = None


CredentialValueKind = Literal["password", "login", "json"]
# Not a vault representation: Carapace refreshes an OAuth state blob and hands out only its access token.
type OAuthAccessTokenKind = Literal["oauth_access_token"]


@runtime_checkable
class CredentialRegistryProtocol(Protocol):
    """Structural type for credential registries — avoids importing the concrete class."""

    async def fetch(self, vault_path: str, kind: CredentialValueKind = "password") -> str: ...
    async def write(self, vault_path: str, value: str) -> None: ...
    async def fetch_metadata(self, vault_path: str) -> CredentialMetadata: ...
    async def search(self, query: str = "") -> list[CredentialMetadata]: ...


class FileCredentialBackendConfig(ConfigModel):
    """Configuration for the file-based credential backend."""

    type: Literal["file"] = "file"
    path: str = ""
    expose: list[str] = []
    hide: list[str] = []


class BasicAuthConfig(ConfigModel):
    """HTTP Basic Auth credentials for a credential backend proxy."""

    username: str
    password: str | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def _normalize(self) -> BasicAuthConfig:
        self.username = self.username.strip()
        if not self.username:
            raise ValueError("basic_auth.username must not be empty")
        return self


class BitwardenCredentialBackendConfig(ConfigModel):
    """Configuration for a Bitwarden/Vaultwarden credential backend."""

    type: Literal["bitwarden"] = "bitwarden"
    url: str = "http://127.0.0.1:8087"
    basic_auth: BasicAuthConfig | None = None
    expose: list[str] = []
    hide: list[str] = []


CredentialBackendConfig = Annotated[
    FileCredentialBackendConfig | BitwardenCredentialBackendConfig,
    Field(discriminator="type"),
]


class CredentialsConfig(ConfigModel):
    """Top-level credential configuration with named backends."""

    backends: dict[str, CredentialBackendConfig] = {}
    # How long the server keeps a value or metadata it read from a backend. A skill command fetches its credentials
    # every time it starts, and a Bitwarden read takes about a second. 0 turns the cache off.
    cache_ttl_seconds: int = Field(default=120, ge=0)

    @model_validator(mode="after")
    def _validate_backend_names(self) -> CredentialsConfig:
        for name in self.backends:
            if "/" in name:
                raise ValueError(f"Backend name {name!r} must not contain '/' (used as vault_path separator)")
        return self

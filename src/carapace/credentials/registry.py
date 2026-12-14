from __future__ import annotations

import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import assert_never

from loguru import logger

from ..models.credentials import (
    BitwardenCredentialBackendConfig,
    CredentialEntry,
    CredentialMetadata,
    CredentialRegistryProtocol,
    CredentialsConfig,
    CredentialValueKind,
    FileCredentialBackendConfig,
)
from ..spans import span
from .bitwarden import BitwardenBackend
from .file import FileVaultBackend
from .protocol import CredentialBackendError, UnsupportedCredentialValueKindError, VaultBackend

FILE_CREDENTIAL_BACKEND_ENV = "CARAPACE_ALLOW_FILE_CREDENTIAL_BACKEND"
_TRUE_ENV_VALUES = {"1", "true", "yes", "on"}
_FALSE_ENV_VALUES = {"", "0", "false", "no", "off"}


def file_credential_backend_allowed_from_env() -> bool:
    raw = os.environ.get(FILE_CREDENTIAL_BACKEND_ENV, "")
    normalized = raw.strip().lower()
    if normalized in _TRUE_ENV_VALUES:
        return True
    if normalized in _FALSE_ENV_VALUES:
        return False
    raise ValueError(f"{FILE_CREDENTIAL_BACKEND_ENV} must be a boolean value (true/false, yes/no, on/off, or 1/0)")


def file_backend_disabled_message(name: str) -> str:
    return (
        f"File credential backend {name!r} is disabled. Remove it from your settings or, only if all users "
        f"are trusted, set {FILE_CREDENTIAL_BACKEND_ENV}=true and restart the server."
    )


class FileBackendDisabledError(CredentialBackendError):
    def __init__(self, name: str) -> None:
        super().__init__(file_backend_disabled_message(name))


class UnknownBackendError(KeyError):
    """Vault path names a backend that is not configured.

    Distinct from a plain ``KeyError`` (backend exists but has no such identifier),
    so callers can tell "backend not configured" apart from "secret missing".
    """


class CredentialRegistry:
    """Routes ``<backend-name>/<identifier>`` vault paths to the correct backend.

    One registry belongs to one user (the server builds a new one when the user's credential config changes), so
    its cache of backend reads is that user's alone and starts empty with every config.
    """

    def __init__(self, *, cache_ttl_seconds: float = 0, clock: Callable[[], float] = time.monotonic) -> None:
        self._backends: dict[str, VaultBackend] = {}
        self._disabled_files: list[str] = []
        # Only the backend read is cached: the gate, the sentinel and the exec's grant still decide every request
        # before it reaches the registry. 0 keeps nothing, so every read goes to the vault.
        self._cache_ttl_seconds = cache_ttl_seconds
        self._clock = clock
        self._values: dict[tuple[str, CredentialValueKind], tuple[float, str]] = {}
        self._metadata: dict[str, tuple[float, CredentialMetadata]] = {}
        # Bumped by every write. A read that was in flight across a write may carry the old value, so it is
        # returned but not kept: an OAuth blob cached from before its refresh would hand out a spent refresh token.
        self._writes = 0

    def register(self, name: str, backend: VaultBackend) -> None:
        self._backends[name] = backend

    def register_disabled_file(self, name: str) -> None:
        self._disabled_files.append(name)
        logger.warning(file_backend_disabled_message(name))

    def _require_complete_search(self) -> None:
        # A partial listing would make stored credentials look as if they had been deleted.
        if self._disabled_files:
            raise FileBackendDisabledError(self._disabled_files[0])

    def _resolve(self, vault_path: str) -> tuple[VaultBackend, str]:
        """Split *vault_path* into backend + identifier and return both."""
        prefix, _, identifier = vault_path.partition("/")
        if not identifier:
            raise UnknownBackendError(f"Invalid vault_path (missing backend prefix): {vault_path!r}")
        backend = self._backends.get(prefix)
        if backend is None:
            if prefix in self._disabled_files:
                raise FileBackendDisabledError(prefix)
            raise UnknownBackendError(f"Unknown credential backend: {prefix!r}")
        return backend, identifier

    def require_supported(self, vault_path: str, kind: CredentialValueKind) -> None:
        backend, _ = self._resolve(vault_path)
        if kind not in backend.supported_kinds:
            name = vault_path.partition("/")[0]
            raise UnsupportedCredentialValueKindError(
                f"Credential backend '{name}' does not support {kind!r} retrieval"
            )

    async def fetch(self, vault_path: str, kind: CredentialValueKind = "password") -> str:
        backend, identifier = self._resolve(vault_path)
        return await self._cached(
            self._values,
            (vault_path, kind),
            lambda: backend.fetch(identifier) if kind == "password" else backend.fetch(identifier, kind),
        )

    async def write(self, vault_path: str, value: str) -> None:
        backend, identifier = self._resolve(vault_path)
        await backend.write(identifier, value)
        self._writes += 1
        for key in [key for key in self._values if key[0] == vault_path]:
            del self._values[key]
        self._metadata.pop(vault_path, None)

    async def fetch_metadata(self, vault_path: str) -> CredentialMetadata:
        backend, identifier = self._resolve(vault_path)
        return await self._cached(self._metadata, vault_path, lambda: backend.fetch_metadata(identifier))

    async def _cached[K, V](self, cache: dict[K, tuple[float, V]], key: K, read: Callable[[], Awaitable[V]]) -> V:
        """*key*'s entry while it is fresh, otherwise a backend read. Expired entries leave memory on every call."""
        now = self._clock()
        for stale in [k for k, (expires, _) in cache.items() if expires <= now]:
            del cache[stale]
        if key in cache:
            return cache[key][1]
        writes = self._writes
        value = await read()
        if self._cache_ttl_seconds and self._writes == writes:
            cache[key] = (self._clock() + self._cache_ttl_seconds, value)
        return value

    @property
    def backend_names(self) -> list[str]:
        return list(self._backends)

    async def search(self, query: str = "") -> list[CredentialMetadata]:
        self._require_complete_search()
        results: list[CredentialMetadata] = []
        for backend in self._backends.values():
            results.extend(await backend.search(query))
        return results

    async def fetch_entry(self, vault_path: str) -> CredentialEntry:
        backend, identifier = self._resolve(vault_path)
        return await backend.fetch_entry(identifier)

    async def search_entries(self, query: str) -> list[CredentialEntry]:
        self._require_complete_search()
        results: list[CredentialEntry] = []
        for backend in self._backends.values():
            results.extend(await backend.search_entries(query))
        return results

    async def close(self) -> None:
        """Close all managed credential backends."""
        self._values.clear()
        self._metadata.clear()
        for backend in self._backends.values():
            await backend.close()


class SessionCredentialRegistry:
    """Credential registry view bound to one session owner."""

    def __init__(
        self,
        *,
        session_id: str,
        resolve_registry: Callable[[str], Awaitable[CredentialRegistryProtocol]],
    ) -> None:
        self._session_id = session_id
        self._resolve_registry = resolve_registry

    async def _registry(self) -> CredentialRegistryProtocol:
        return await self._resolve_registry(self._session_id)

    async def fetch(self, vault_path: str, kind: CredentialValueKind = "password") -> str:
        with span("credential", vault_path, fetch=kind):
            registry = await self._registry()
            return await registry.fetch(vault_path) if kind == "password" else await registry.fetch(vault_path, kind)

    async def write(self, vault_path: str, value: str) -> None:
        await (await self._registry()).write(vault_path, value)

    async def fetch_metadata(self, vault_path: str) -> CredentialMetadata:
        with span("credential", vault_path, fetch="metadata"):
            return await (await self._registry()).fetch_metadata(vault_path)

    async def search(self, query: str = "") -> list[CredentialMetadata]:
        return await (await self._registry()).search(query)


async def build_credential_registry(
    config: CredentialsConfig,
    data_dir: Path,
    *,
    file_backend_allowed: bool | None = None,
) -> CredentialRegistry:
    """Create a :class:`CredentialRegistry` from the ``credentials`` config block."""
    is_file_backend_allowed = (
        file_credential_backend_allowed_from_env() if file_backend_allowed is None else file_backend_allowed
    )
    registry = CredentialRegistry(cache_ttl_seconds=config.cache_ttl_seconds)
    for name, cfg in config.backends.items():
        match cfg:
            case FileCredentialBackendConfig():
                if not is_file_backend_allowed:
                    registry.register_disabled_file(name)
                    continue
                if cfg.path:
                    raw = Path(cfg.path)
                    path = raw if raw.is_absolute() else data_dir / raw
                else:
                    path = data_dir / "secrets.env"
                registry.register(name, FileVaultBackend(name=name, path=path, cfg=cfg))
            case BitwardenCredentialBackendConfig():
                registry.register(name, BitwardenBackend(name=name, base_url=cfg.url, cfg=cfg))
                logger.info(f"Bitwarden backend '{name}' configured at {cfg.url}")
            case _:
                assert_never(cfg)
    return registry

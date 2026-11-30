from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

import httpx
from loguru import logger

from ..models.credentials import (
    BitwardenCredentialBackendConfig,
    CredentialEntry,
    CredentialEntryType,
    CredentialMetadata,
    CredentialValueKind,
)
from .protocol import CredentialBackendError, UnsupportedCredentialValueKindError, is_exposed, require_exposed

# Item ids are lowercase UUIDs. Anything else would reach the `bw serve` URL as path segments (`../password/<id>`)
# or as another spelling of an id, and so get past `hide`, which compares the identifier as given.
_ITEM_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

# Bitwarden's item `type` numbers.
_ITEM_TYPES: dict[int, CredentialEntryType] = {1: "login", 2: "secure_note", 3: "card", 4: "identity", 5: "ssh_key"}


def _uri_host(uri: str) -> str | None:
    # Bitwarden keeps a URI as it was typed, often without a scheme ("example.com").
    return urlsplit(uri if "://" in uri else f"//{uri}").hostname


class BitwardenBackend:
    """Talks to an external ``bw serve`` instance (companion container / Pod).

    Expects ``bw serve`` to already be running at *base_url* — carapace does not
    manage the process lifecycle.  In Docker Compose the ``bw serve`` container
    shares the network namespace via ``network_mode: service:carapace``; in
    Kubernetes the Helm chart runs it as a companion Pod behind an nginx proxy.
    """

    supported_kinds: frozenset[CredentialValueKind] = frozenset(("password", "login", "json"))

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        cfg: BitwardenCredentialBackendConfig,
    ) -> None:
        self._name = name
        self._cfg = cfg
        self._base_url = base_url.rstrip("/")
        auth = None
        if cfg.basic_auth is not None:
            if cfg.basic_auth.password is None:
                raise ValueError(f"Bitwarden backend {name!r} basic_auth.password is required")
            auth = httpx.BasicAuth(cfg.basic_auth.username, cfg.basic_auth.password)
        self._client = httpx.AsyncClient(base_url=base_url, timeout=30.0, auth=auth)

    async def _get(
        self,
        path: str,
        *,
        operation: str,
        params: dict[str, str] | None = None,
    ) -> httpx.Response:
        try:
            if params is not None:
                return await self._client.get(path, params=params)
            return await self._client.get(path)
        except httpx.RequestError as exc:
            message = (
                f"Bitwarden credential backend {self._name!r} is unreachable at {self._base_url} "
                f"while trying to {operation}. Check that the `bw serve` sidecar or proxy is running, "
                "unlocked, and reachable from the Carapace server."
            )
            logger.exception(f"{message} Request target: {self._base_url}{path}")
            raise CredentialBackendError(message) from exc

    async def _put(self, path: str, *, json_body: dict, operation: str) -> httpx.Response:
        try:
            return await self._client.put(path, json=json_body)
        except httpx.RequestError as exc:
            message = (
                f"Bitwarden credential backend {self._name!r} is unreachable at {self._base_url} "
                f"while trying to {operation}. Check that the `bw serve` sidecar or proxy is running, "
                "unlocked, and reachable from the Carapace server."
            )
            logger.exception(f"{message} Request target: {self._base_url}{path}")
            raise CredentialBackendError(message) from exc

    def _vault_path(self, uuid: str) -> str:
        return f"{self._name}/{uuid}"

    def _require_item_id(self, identifier: str) -> None:
        """Raise ``KeyError`` for anything but an exposed item id, before it goes into a `bw serve` URL."""
        if not _ITEM_ID.fullmatch(identifier):
            raise KeyError(f"Credential '{identifier}' not found in backend '{self._name}'")
        require_exposed(identifier, self._cfg, self._name)

    async def fetch(self, identifier: str, kind: CredentialValueKind = "password") -> str:
        """Fetch a password, login name, or provider-specific JSON by item UUID."""
        self._require_item_id(identifier)
        object_type = {"password": "password", "login": "username", "json": "item"}[kind]
        resp = await self._get(f"/object/{object_type}/{identifier}", operation=f"fetch {kind}")
        if resp.status_code == 404:
            raise KeyError(f"Credential '{identifier}' not found in backend '{self._name}'")
        if resp.status_code == 400:
            raise UnsupportedCredentialValueKindError(
                f"Bitwarden item {identifier!r} in backend '{self._name}' does not support {kind!r} retrieval"
            )
        if resp.status_code >= 400:
            raise CredentialBackendError(
                f"Bitwarden credential backend '{self._name}' failed to fetch {kind!r} (HTTP {resp.status_code})"
            )
        data = resp.json().get("data", {})
        return json.dumps(data, separators=(",", ":")) if kind == "json" else data.get("data", "")

    async def write(self, identifier: str, value: str) -> None:
        """Store *value* in the item's login password field (read-modify-write via bw serve)."""
        self._require_item_id(identifier)
        resp = await self._get(f"/object/item/{identifier}", operation="fetch item for update")
        if resp.status_code == 404:
            raise KeyError(f"Credential '{identifier}' not found in backend '{self._name}'")
        resp.raise_for_status()
        item = resp.json().get("data", {})
        login = item.get("login")
        if not isinstance(login, dict):
            raise CredentialBackendError(
                f"Bitwarden item {identifier!r} in backend '{self._name}' has no login field to store the secret in"
            )
        login["password"] = value
        put_resp = await self._put(f"/object/item/{identifier}", json_body=item, operation="update item")
        put_resp.raise_for_status()

    async def _fetch_item(self, identifier: str) -> dict[str, Any]:
        self._require_item_id(identifier)
        resp = await self._get(f"/object/item/{identifier}", operation="fetch item metadata")
        if resp.status_code == 404:
            raise KeyError(f"Credential '{identifier}' not found in backend '{self._name}'")
        resp.raise_for_status()
        return resp.json().get("data", {})

    async def _exposed_items(self, query: str) -> list[dict[str, Any]]:
        params: dict[str, str] | None = {"search": query} if query else None
        resp = await self._get("/list/object/items", operation="list items", params=params)
        resp.raise_for_status()
        items = resp.json().get("data", {}).get("data", [])
        return [item for item in items if is_exposed(item.get("id", ""), self._cfg)]

    async def _folder_names(self) -> dict[str, str]:
        resp = await self._get("/list/object/folders", operation="list folders")
        resp.raise_for_status()
        # The list includes "No Folder" with a null id.
        return {
            folder["id"]: folder["name"] for folder in resp.json().get("data", {}).get("data", []) if folder.get("id")
        }

    def _entry(self, item: dict[str, Any], folders: dict[str, str]) -> CredentialEntry:
        item_id = item.get("id", "")
        login = item.get("login") or {}
        uris = [uri["uri"] for uri in login.get("uris") or [] if uri.get("uri")]
        folder_id = item.get("folderId")
        return CredentialEntry(
            vault_path=self._vault_path(item_id),
            name=item.get("name", item_id),
            backend=self._name,
            type=_ITEM_TYPES.get(item.get("type", 0)),
            username=login.get("username") or None,
            host=_uri_host(uris[0]) if uris else None,
            folder=folders.get(folder_id) if folder_id else None,
        )

    async def fetch_metadata(self, identifier: str) -> CredentialMetadata:
        """Fetch item metadata by UUID."""
        item = await self._fetch_item(identifier)
        return CredentialMetadata(
            vault_path=self._vault_path(identifier),
            name=item.get("name", identifier),
        )

    async def search(self, query: str = "") -> list[CredentialMetadata]:
        """List items, optionally filtered by search query."""
        results: list[CredentialMetadata] = []
        for item in await self._exposed_items(query):
            item_id = item.get("id", "")
            results.append(CredentialMetadata(vault_path=self._vault_path(item_id), name=item.get("name", item_id)))
        return results

    async def fetch_entry(self, identifier: str) -> CredentialEntry:
        item = await self._fetch_item(identifier)
        folders = await self._folder_names() if item.get("folderId") else {}
        return self._entry(item, folders)

    async def search_entries(self, query: str) -> list[CredentialEntry]:
        """Items matching *query* by `bw serve`'s own search, which covers name, username and URIs, not folders."""
        items = await self._exposed_items(query)
        folders = await self._folder_names() if any(item.get("folderId") for item in items) else {}
        return [self._entry(item, folders) for item in items]

    async def close(self) -> None:
        await self._client.aclose()

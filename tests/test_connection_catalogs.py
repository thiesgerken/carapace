"""Which endpoint and key the listing of a connection uses."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from carapace.codex_auth import CodexAccounts
from carapace.llm import infer_model_with_retry_transport
from carapace.model_catalog import CatalogError, CatalogModel
from carapace.models.config import ModelConnection
from carapace.server import model_catalogs
from carapace.server.model_catalogs import fetch_connection_catalog, has_catalog

_FETCHERS = {
    "openai": "fetch_openai_catalog",
    "anthropic": "fetch_anthropic_catalog",
    "google": "fetch_google_catalog",
    "openrouter": "fetch_openrouter_catalog",
}

# Only ChatGPT asks for them.
_ACCOUNTS = MagicMock(spec=CodexAccounts)


def _connection(type_: str, **fields: Any) -> ModelConnection:
    api = {"api": "responses"} if type_ == "openai" else {}
    return ModelConnection.model_validate({"prefix": "p", "type": type_, "name": "Provider"} | api | fields)


@pytest.fixture()
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str | None]]:
    """Base URL and key of each listing, with an environment that has neither."""
    calls: list[tuple[str, str | None]] = []

    async def fetch(base_url: str, api_key: str | None) -> list[CatalogModel]:
        calls.append((base_url, api_key))
        return []

    for name in _FETCHERS.values():
        monkeypatch.setattr(model_catalogs, name, fetch)
    for provider in ("OPENAI", "ANTHROPIC", "GOOGLE", "GEMINI", "OPENROUTER"):
        monkeypatch.delenv(f"{provider}_API_KEY", raising=False)
    for variable in ("OPENAI_BASE_URL", "ANTHROPIC_BASE_URL", "GOOGLE_GEMINI_BASE_URL"):
        monkeypatch.delenv(variable, raising=False)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("type_", "key_variable", "base_url_variable"),
    [
        ("openai", "OPENAI_API_KEY", "OPENAI_BASE_URL"),
        ("anthropic", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"),
        ("google", "GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL"),
        ("openrouter", "OPENROUTER_API_KEY", None),
    ],
)
async def test_the_listing_goes_where_the_requests_go(
    calls, monkeypatch: pytest.MonkeyPatch, type_: str, key_variable: str, base_url_variable: str | None
) -> None:
    connection = _connection(type_)

    def request_url() -> str:
        return infer_model_with_retry_transport(f"{connection.provider}:vendor/model").base_url.rstrip("/")

    with pytest.raises(CatalogError, match=f"Provider has no API key.*{key_variable}"):
        await fetch_connection_catalog(connection, _ACCOUNTS)
    monkeypatch.setenv(key_variable, "from-env")
    await fetch_connection_catalog(connection, _ACCOUNTS)
    assert calls == [(request_url(), "from-env")]

    await fetch_connection_catalog(_connection(type_, api_key="stored"), _ACCOUNTS)
    assert calls[-1] == (request_url(), "stored")

    if base_url_variable is not None:
        # The key in the environment is the proxy's now, so the provider must not get it.
        monkeypatch.setenv(base_url_variable, "https://llm.example.com/v1")
        await fetch_connection_catalog(connection, _ACCOUNTS)
        assert calls[-1] == ("https://llm.example.com/v1", "from-env")
        assert request_url() == "https://llm.example.com/v1"


@pytest.mark.asyncio
async def test_vertex_has_no_catalog() -> None:
    connection = _connection("google-vertex")
    assert not has_catalog(connection)
    with pytest.raises(CatalogError, match="'google-vertex' have no model list"):
        await fetch_connection_catalog(connection, _ACCOUNTS)

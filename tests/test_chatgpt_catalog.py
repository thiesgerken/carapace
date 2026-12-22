"""The ChatGPT catalog against a fake Codex backend that knows each account by its ID."""

from __future__ import annotations

import asyncio
import gc
import json
from collections.abc import Awaitable, Callable, Iterator
from functools import partial
from typing import Any

import httpx2
import pytest
from loguru import logger
from tenacity import wait_none

from carapace import llm
from carapace.auth import AuthStore
from carapace.codex_auth import CodexAccounts, CodexCredentialStore
from carapace.database.engine import SessionFactory
from carapace.model_catalog import CatalogError, CatalogModel, ModelKind, chatgpt, fetch_chatgpt_catalog
from carapace.models.config import AuthConfig
from tests.test_codex_auth import _access_token, _credentials

Answer = Callable[[httpx2.Request], Awaitable[httpx2.Response]]


def _model(slug: str, **fields: Any) -> dict[str, Any]:
    levels = [{"effort": effort, "description": effort} for effort in ("low", "high")]
    modalities = ["text", "image"]
    shape = {"context_window": 400_000, "input_modalities": modalities, "supported_reasoning_levels": levels}
    return {"slug": slug, "visibility": "list", "available_in_plans": ["plus"]} | shape | fields


@pytest.fixture()
def backend(monkeypatch: pytest.MonkeyPatch) -> dict[str, Answer | list[dict[str, Any]]]:
    """What the backend answers per account: a model list, or a function for anything else."""
    answers: dict[str, Answer | list[dict[str, Any]]] = {}

    async def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.host != "chatgpt.com":
            return await answers["auth"](request)  # type: ignore[operator]
        assert request.url.path == "/backend-api/codex/models"
        assert request.url.params["client_version"] == "99.0.0"
        answer = answers[request.headers["chatgpt-account-id"]]
        return httpx2.Response(200, json={"models": answer}) if isinstance(answer, list) else await answer(request)

    # The real client on top of the fake backend: its retries raise errors of their own.
    transport = partial(llm.AsyncHTTPX2TenacityTransport, wrapped=httpx2.MockTransport(respond))
    monkeypatch.setattr(llm, "AsyncHTTPX2TenacityTransport", transport)
    monkeypatch.setattr(llm, "wait_retry_after", lambda **_: wait_none())
    return answers


@pytest.fixture()
def auth(db_factory: SessionFactory, tmp_path) -> AuthStore:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    for username in ("ada", "bob", "eve"):
        store.create_user(username=username, password="secret")
    return store


@pytest.fixture()
def accounts(auth: AuthStore, db_factory: SessionFactory) -> CodexAccounts:
    store = CodexCredentialStore(db_factory)
    for user in ("ada", "bob"):
        store.connect(user, _credentials(user), email=f"{user}@example.com")
    return CodexAccounts(store)


@pytest.fixture()
def logged() -> Iterator[list[str]]:
    lines: list[str] = []
    handler = logger.add(lines.append, level="DEBUG")
    yield lines
    logger.remove(handler)


async def test_the_catalog_is_the_union_of_the_listed_models_of_all_plans(backend, accounts: CodexAccounts) -> None:
    none = {"effort": "none", "description": "Off"}
    backend["ada"] = [_model("small", supported_reasoning_levels=[none, {"effort": "low"}]), _model("both")]
    backend["bob"] = [_model("both"), _model("big", input_modalities=["text"]), _model("secret", visibility="hide")]

    catalog = await fetch_chatgpt_catalog(accounts.connected_providers())

    chat = {"kind": ModelKind.chat, "context_window": 400_000, "vision": True, "thinking": True}
    assert catalog.models == [
        CatalogModel(name="big", **chat | {"vision": False}, thinking_optional=False, thinking_efforts=("low", "high")),
        CatalogModel(name="both", **chat, thinking_optional=False, thinking_efforts=("low", "high")),
        CatalogModel(name="small", **chat, thinking_optional=True, thinking_efforts=("low",)),
    ]
    assert catalog.failed_users == ()


async def test_missing_metadata_is_unknown(backend, accounts: CodexAccounts) -> None:
    backend["ada"] = [{"slug": "bare", "visibility": "list"}]
    backend["bob"] = [{"slug": "empty", "visibility": "list", "supported_reasoning_levels": []}]

    catalog = await fetch_chatgpt_catalog(accounts.connected_providers())

    assert catalog.models == [CatalogModel(name=name, kind=ModelKind.chat) for name in ("bare", "empty")]


async def test_a_failing_login_is_skipped_and_its_details_stay_out_of_the_log(
    backend, accounts: CodexAccounts, logged: list[str]
) -> None:
    async def expired(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, json={"error": {"message": "token of bob@example.com expired"}})

    async def revoked(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(400, json={"error": "invalid_grant", "error_description": "bob@example.com revoked"})

    backend |= {"ada": [_model("small")], "bob": expired, "auth": revoked}

    catalog = await fetch_chatgpt_catalog(accounts.connected_providers())

    assert [model.name for model in catalog.models] == ["small"]
    assert catalog.failed_users == ("bob",)
    text = "".join(logged)
    assert "user 'bob' could not be read: CredentialsRefreshError" in text
    assert "@example.com" not in text and "refresh-1" not in text


@pytest.mark.parametrize(
    ("models", "refresh", "error"),
    [
        (httpx2.Response(429), None, "HTTPStatusError"),
        (httpx2.Response(503), None, "HTTPStatusError"),
        (httpx2.Response(200, content=b"{", headers={"Content-Type": "application/json"}), None, "JSONDecodeError"),
        (httpx2.Response(401), httpx2.Response(503), "CodexUnavailableError"),
    ],
)
async def test_no_failure_of_one_user_reaches_the_others_or_the_log(
    backend,
    accounts: CodexAccounts,
    logged: list[str],
    models: httpx2.Response,
    refresh: httpx2.Response | None,
    error: str,
) -> None:
    def always(response: httpx2.Response | None) -> Answer:
        async def answer(_request: httpx2.Request) -> httpx2.Response:
            assert response is not None
            return httpx2.Response(response.status_code, content=response.content, headers=response.headers)

        return answer

    backend |= {"ada": [_model("small")], "bob": always(models), "auth": always(refresh)}

    catalog = await fetch_chatgpt_catalog(accounts.connected_providers())

    assert ([model.name for model in catalog.models], catalog.failed_users) == (["small"], ("bob",))
    text = "".join(logged)
    assert f"user 'bob' could not be read: {error}" in text
    assert "refresh-1" not in text and _credentials("bob").access_token not in text


async def test_a_failure_after_a_cancelled_request_is_not_logged(
    backend, accounts: CodexAccounts, caplog: pytest.LogCaptureFixture
) -> None:
    asked, released = asyncio.Event(), asyncio.Event()

    async def fail_late(_request: httpx2.Request) -> httpx2.Response:
        asked.set()
        await released.wait()
        raise RuntimeError("bob@example.com")

    backend |= {"ada": fail_late, "bob": fail_late}
    request = asyncio.create_task(fetch_chatgpt_catalog(accounts.connected_providers()))
    await asked.wait()
    request.cancel()
    await asyncio.wait([request])
    queries = list(chatgpt._running)
    assert len(queries) == 2

    released.set()
    await asyncio.wait(queries)
    del queries
    gc.collect()

    assert chatgpt._running == set()
    assert "bob@example.com" not in caplog.text


async def test_a_slow_login_is_skipped_but_its_token_refresh_still_completes(
    backend, accounts: CodexAccounts, db_factory: SessionFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chatgpt, "_TIMEOUT_SECONDS", 0.05)
    released = asyncio.Event()

    async def expired_once(request: httpx2.Request) -> httpx2.Response:
        if request.headers["authorization"].endswith(rotated):
            return httpx2.Response(200, json={"models": []})
        return httpx2.Response(401)

    async def refresh(request: httpx2.Request) -> httpx2.Response:
        await released.wait()
        return httpx2.Response(200, json={"access_token": rotated, "refresh_token": "refresh-2"})

    rotated = _access_token("bob", email="rotated@example.com")
    backend |= {"ada": [_model("small")], "bob": expired_once, "auth": refresh}

    catalog = await fetch_chatgpt_catalog(accounts.connected_providers())
    assert catalog.failed_users == ("bob",)
    [overdue] = chatgpt._running
    released.set()
    await overdue

    assert CodexCredentialStore(db_factory).load("bob").refresh_token == "refresh-2"
    assert chatgpt._running == set()


async def test_without_a_usable_login_the_error_says_why(backend, accounts: CodexAccounts) -> None:
    async def broken(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=json.dumps({"unexpected": True}))

    backend |= {"ada": broken, "bob": broken}

    with pytest.raises(CatalogError, match="login of any connected user"):
        await fetch_chatgpt_catalog(accounts.connected_providers())
    with pytest.raises(CatalogError, match="No user has connected"):
        await fetch_chatgpt_catalog({})


def test_only_enabled_users_with_a_subscription_are_queried(auth: AuthStore, accounts: CodexAccounts) -> None:
    assert list(accounts.connected_providers()) == ["ada", "bob"]
    assert accounts.connected_providers()["ada"] is accounts.provider_for("ada")

    auth.update_user("bob", {"enabled": False})

    assert list(accounts.connected_providers()) == ["ada"]

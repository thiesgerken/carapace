from __future__ import annotations

import asyncio
import io
import json
import logging
import secrets
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx2
import pytest
import uvicorn
import websockets
from loguru import logger
from pydantic_ai.providers.openai_codex import CredentialsRefreshError, OpenAICodexCredentials
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket
from tenacity import wait_none

from carapace import codex_auth
from carapace.api_keys import Access, ApiKeyGrant, ApiKeyStore, Scope
from carapace.artifact_shares import ArtifactShareStore
from carapace.auth import AuthStore
from carapace.codex_auth import CODEX_RECONNECT_MESSAGE, CODEX_UNAVAILABLE_MESSAGE, CodexAccounts, CodexCredentialStore
from carapace.database.engine import SecretNotSavedError, SessionFactory
from carapace.llm import make_model_factory, retry_http_client
from carapace.models.config import AuthConfig, Config, ConnectionType, ModelConnection, Secret
from carapace.models.user import UserConfig, UserGitConfig
from carapace.platform_store import PlatformSettingsStore
from carapace.server import _setup_logging
from carapace.ws_models import TurnMessage
from tests.model_entries import agent_config, model_entry
from tests.rejected_writes import reject_writes
from tests.runtime_mocks import make_runtime_mock
from tests.session_helpers import _drain_background_tasks, _FakeSubscriber, _make_engine, _patch_sentinel
from tests.test_proxy import _sandbox_manager


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> Iterator[io.StringIO]:
    """What the server logs at DEBUG level."""
    names = [None, "uvicorn", "uvicorn.error", "uvicorn.access", "fastapi"]
    before = [(item, item.handlers, item.level, item.propagate) for item in map(logging.getLogger, names)]
    output = io.StringIO()
    monkeypatch.setattr(sys, "stderr", output)
    _setup_logging("DEBUG")
    yield output
    logger.remove()
    logger.configure(patcher=lambda _record: None)
    for item, handlers, level, propagate in before:
        item.handlers, item.propagate = handlers, propagate
        item.setLevel(level)


@pytest.fixture
def credentials(db_factory, tmp_path: Path) -> dict[str, str]:
    """Real ones, in the formats the server issues."""
    auth = AuthStore(db_factory, AuthConfig(), tmp_path)
    auth.create_user(username="thies", password="secret")
    cookie = auth.issue_session_token(auth.create_session(username="thies"))
    ticket = auth.issue_websocket_token(cookie)
    assert ticket is not None
    grants = [ApiKeyGrant(scope=Scope.sessions, access=Access.read)]
    _info, api_key = ApiKeyStore(db_factory, auth).create_key(user="thies", name="script", grants=grants)
    return {"cookie": cookie, "ticket": ticket, "api_key": api_key}


async def _connect(app: Starlette, path: str, headers: dict[str, str] | None = None) -> None:
    """Open one WebSocket to *app* behind the server's own HTTP stack."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, log_level="debug"))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            # The client logs its own side of the handshake, which the server never sees.
            client_log = logging.getLogger("test.websocket-client")
            client_log.disabled = True
            url = f"ws://127.0.0.1:{listener.getsockname()[1]}{path}"
            async with websockets.connect(url, logger=client_log, additional_headers=headers) as client:
                await client.wait_closed()
        finally:
            server.should_exit = True
            await serving


def _assert_absent(credentials: dict[str, str], output: str) -> None:
    for name, credential in credentials.items():
        # Neither whole nor cut off, as loguru shows long values.
        assert credential[:40] not in output, name


async def test_credentials_of_a_websocket_handshake_do_not_reach_the_log(
    log: io.StringIO, credentials: dict[str, str]
) -> None:
    async def endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.close()

    app = Starlette(routes=[WebSocketRoute("/chat", endpoint)])
    path = f"/chat?client_id=tab&%74icket={credentials['ticket']}&api_key={credentials['api_key']}&observe=true"

    await _connect(app, path, {"Cookie": f"carapace_session={credentials['cookie']}"})

    output = log.getvalue()
    _assert_absent(credentials, output)
    # Uvicorn's line, and those of its websockets protocol for the request and its headers.
    assert output.count("/chat?client_id=tab&%74icket=[redacted]&api_key=[redacted]&observe=true") == 2
    assert "cookie: carapace_session=[redacted]" in output


async def test_credentials_in_a_traceback_do_not_reach_the_log(log: io.StringIO, credentials: dict[str, str]) -> None:
    def check(api_key: str, ticket: str, cookie: str) -> None:
        raise RuntimeError("database is locked")

    async def endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        check(**websocket.query_params, cookie=websocket.cookies["carapace_session"])

    app = Starlette(routes=[WebSocketRoute("/chat", endpoint)])

    await _connect(
        app,
        f"/chat?ticket={credentials['ticket']}&api_key={credentials['api_key']}",
        {"Cookie": f"carapace_session={credentials['cookie']}"},
    )

    output = log.getvalue()
    assert "database is locked" in output
    _assert_absent(credentials, output)


_REFRESH_TOKEN = "rt-demo-refresh-token"
_CODEX_MODEL = "openai-codex:gpt-5.5"


def _connection_refused(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("connection refused", request=request)


def _timeout(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("no answer", request=request)


def _answers(status: int, error: str) -> Callable[[httpx2.Request], httpx2.Response]:
    return lambda request: httpx2.Response(status, json={"error": error}, request=request)


async def _turn_with_a_refresh(
    db_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    token_endpoint: Callable[[httpx2.Request], httpx2.Response],
) -> tuple[_FakeSubscriber, str]:
    """Run a chat turn whose ChatGPT login has to be refreshed. Returns what the chat gets and the stored events."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return token_endpoint(request) if request.url.host == "auth.openai.com" else httpx2.Response(401)

    def http_client() -> httpx2.AsyncClient:
        """The real client with its retries, but without the waits between them."""
        client = retry_http_client()
        client._transport.wrapped = httpx2.MockTransport(handler)
        client._transport.config["wait"] = wait_none()
        return client

    monkeypatch.setattr(codex_auth, "retry_http_client", http_client)
    roles = dict.fromkeys(("model", "sentinel_model", "title_model"), _CODEX_MODEL)
    config = Config(agent=agent_config(model_entry(_CODEX_MODEL), **roles))
    subscriber = _FakeSubscriber()
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory, config=config)
        engine._model_factory = make_model_factory(config, CodexAccounts(CodexCredentialStore(db_factory)).provider_for)
        session_id = engine.session_mgr.create_session("user", user="thies").session_id
        engine.subscribe(session_id, subscriber)
        await engine.send_message(session_id, TurnMessage(content="hello"))
        active = engine.get_active(session_id)
        assert active is not None
        await _drain_background_tasks(active)
    return subscriber, json.dumps(engine.session_mgr.load_events(session_id))


@pytest.fixture
def codex_login(db_factory, tmp_path: Path) -> OpenAICodexCredentials:
    """The stored ChatGPT login of thies, which the backend doesn't accept any more."""
    AuthStore(db_factory, AuthConfig(), tmp_path).create_user(username="thies", password="secret")
    login = OpenAICodexCredentials(access_token="expired", refresh_token=_REFRESH_TOKEN, account_id="acct-1")
    CodexCredentialStore(db_factory).connect("thies", login, email=None)
    return login


@pytest.mark.parametrize(
    ("token_endpoint", "shown"),
    [
        pytest.param(_answers(429, "slow_down"), CODEX_UNAVAILABLE_MESSAGE, id="429"),
        pytest.param(_answers(500, "server_error"), CODEX_UNAVAILABLE_MESSAGE, id="500"),
        pytest.param(_answers(503, "server_error"), CODEX_UNAVAILABLE_MESSAGE, id="503"),
        pytest.param(_connection_refused, CODEX_UNAVAILABLE_MESSAGE, id="refused"),
        pytest.param(_timeout, CODEX_UNAVAILABLE_MESSAGE, id="timeout"),
        pytest.param(_answers(400, "invalid_grant"), CODEX_RECONNECT_MESSAGE, id="rejected"),
    ],
)
async def test_failed_refresh_in_a_chat_turn_keeps_the_refresh_token_out_of_the_log(
    log: io.StringIO,
    db_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    codex_login: OpenAICodexCredentials,
    token_endpoint: Callable[[httpx2.Request], httpx2.Response],
    shown: str,
) -> None:
    subscriber, _events = await _turn_with_a_refresh(db_factory, tmp_path, monkeypatch, token_endpoint)

    assert _REFRESH_TOKEN[:12] not in log.getvalue()
    # The frame that holds the form: whether loguru shows its variables depends on pydantic-ai's line breaks.
    assert "post_token_request" not in log.getvalue()
    assert "ChatGPT subscription refresh failed" in log.getvalue()
    assert subscriber.errors == [shown]
    assert CodexCredentialStore(db_factory).load("thies") == codex_login


async def test_rejected_refresh_carries_no_request_for_callers_that_log_it(
    log: io.StringIO, db_factory, monkeypatch: pytest.MonkeyPatch, codex_login: OpenAICodexCredentials
) -> None:
    # Titles and memory log every error with its traceback.
    transport = httpx2.MockTransport(_answers(400, "invalid_grant"))
    monkeypatch.setattr(codex_auth, "retry_http_client", lambda: httpx2.AsyncClient(transport=transport))
    provider = CodexAccounts(CodexCredentialStore(db_factory)).provider_for("thies")

    try:
        await provider._refresh_grant(codex_login, provider._http_client)
    except CredentialsRefreshError:
        logger.exception("Title generation failed")

    assert "invalid_grant" in log.getvalue()
    assert "post_token_request" not in log.getvalue()


async def test_refreshed_login_that_cannot_be_saved_stays_out_of_log_events_and_chat(
    log: io.StringIO,
    db_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    codex_login: OpenAICodexCredentials,
) -> None:
    # Rejects the refreshed login, because ada has the account already.
    AuthStore(db_factory, AuthConfig(), tmp_path).create_user(username="ada", password="secret")
    taken = OpenAICodexCredentials(access_token="other", refresh_token="other", account_id="acct-2")
    CodexCredentialStore(db_factory).connect("ada", taken, email=None)
    with db_factory.begin() as db:
        db.execute(text("CREATE UNIQUE INDEX one_user_per_account ON user_codex_credentials (account_id)"))
    refreshed = {"access_token": "at-demo-new-access", "refresh_token": "rt-demo-new-refresh", "account_id": "acct-2"}

    subscriber, events = await _turn_with_a_refresh(
        db_factory, tmp_path, monkeypatch, lambda request: httpx2.Response(200, json=refreshed, request=request)
    )

    assert "The database rejected the change" in log.getvalue()
    for output in (log.getvalue(), events, *subscriber.errors, *map(str, subscriber.tracebacks)):
        assert "at-demo-new" not in output
        assert "rt-demo-new" not in output


def test_model_keys_that_cannot_be_saved_stay_out_of_the_log(log: io.StringIO, db_factory) -> None:
    with db_factory.begin() as db:
        db.execute(text("CREATE UNIQUE INDEX one_connection_per_name ON model_connections (name)"))
    key = Secret(raw="sk-demo-model-key")
    agent = agent_config(model_entry("anthropic:large"))
    twins = [ModelConnection(prefix=p, type=ConnectionType.openrouter, name="Twin", api_key=key) for p in ("a", "b")]

    try:
        PlatformSettingsStore(db_factory).save_agent_config(agent.model_copy(update={"connections": twins}))
    except SecretNotSavedError:
        logger.exception("Saving the models failed")

    assert "Saving the models failed" in log.getvalue()
    assert "sk-demo-mod" not in log.getvalue()


def _rolled_back_user(factory: SessionFactory, tmp_path: Path) -> None:
    store = AuthStore(factory, AuthConfig(), tmp_path)
    config = UserConfig(git=UserGitConfig(token="demo-secret"))
    before = store.create_user(username="ada", password="secret", config=config)
    changed = store.update_user("ada", {"config": UserConfig()})
    reject_writes(factory, "users")
    store.rollback_user_change("ada", changed, before)


def _bootstrap_admin(factory: SessionFactory, tmp_path: Path) -> None:
    reject_writes(factory, "users")
    AuthStore(factory, AuthConfig(), tmp_path).ensure_bootstrap_admin()


def _artifact_share(factory: SessionFactory, _tmp_path: Path) -> None:
    reject_writes(factory, "artifacts")
    ArtifactShareStore(factory).enable("thies", "report")


def _sandbox_token(factory: SessionFactory, tmp_path: Path) -> None:
    reject_writes(factory, "sandbox_tokens")
    manager = _sandbox_manager(
        runtime=make_runtime_mock(), data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=factory
    )
    manager._session_lifecycle.get_or_create_token("session")


@pytest.mark.parametrize("write", [_rolled_back_user, _bootstrap_admin, _artifact_share, _sandbox_token])
def test_other_secrets_that_cannot_be_saved_stay_out_of_the_log(
    log: io.StringIO,
    db_factory: SessionFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    write: Callable[[SessionFactory, Path], None],
) -> None:
    monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", "demo-secret-of-the-admin")
    monkeypatch.setattr(secrets, "token_urlsafe", lambda _size=None: "demo-secret")
    monkeypatch.setattr(secrets, "token_hex", lambda _size=None: "demo-secret")

    try:
        write(db_factory, tmp_path)
    except SecretNotSavedError as error:
        # Starlette's middleware raises errors again from their context, which would bring the original back.
        assert (error.__cause__, error.__context__) == (None, None)
        logger.exception("Saving failed")

    assert "The database rejected the change" in log.getvalue()
    assert "demo-secret" not in log.getvalue()


@pytest.mark.parametrize("rows", [1, 2])
def test_database_errors_do_not_quote_the_values(db_factory, rows: int) -> None:
    with pytest.raises(DBAPIError) as failed, db_factory.begin() as db:
        db.execute(text("INSERT INTO missing VALUES (:value)"), [{"value": "demo-value"}] * rows)

    assert "missing" in str(failed.value)
    assert "demo-value" not in str(failed.value)

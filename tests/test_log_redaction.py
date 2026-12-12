from __future__ import annotations

import asyncio
import io
import logging
import socket
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
import websockets
from loguru import logger
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket

from carapace.api_keys import Access, ApiKeyGrant, ApiKeyStore, Scope
from carapace.auth import AuthStore
from carapace.models.config import AuthConfig
from carapace.server import _setup_logging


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

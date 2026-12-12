from __future__ import annotations

import asyncio
import io
import logging
import socket
import sys
from collections.abc import Iterator

import pytest
import uvicorn
import websockets
from loguru import logger
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket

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


async def _connect(app: Starlette, path: str) -> None:
    """Open one WebSocket to *app* behind the server's own HTTP stack."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, log_level="debug"))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            # The client logs its own side of the handshake, which the server never sees.
            client_log = logging.getLogger("test.websocket-client")
            client_log.disabled = True
            async with websockets.connect(
                f"ws://127.0.0.1:{listener.getsockname()[1]}{path}", logger=client_log
            ) as client:
                await client.wait_closed()
        finally:
            server.should_exit = True
            await serving


async def test_credentials_in_a_websocket_url_do_not_reach_the_log(log: io.StringIO) -> None:
    async def endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.close()

    app = Starlette(routes=[WebSocketRoute("/chat", endpoint)])

    await _connect(app, "/chat?client_id=tab&ticket=secret-ticket&api_key=secret%2Bkey&observe=true")

    output = log.getvalue()
    assert "secret" not in output
    # Both lines that carry the URL: uvicorn's and the one of its websockets protocol.
    assert output.count("/chat?client_id=tab&ticket=[redacted]&api_key=[redacted]&observe=true") == 2


async def test_credentials_in_a_websocket_url_do_not_reach_a_logged_traceback(log: io.StringIO) -> None:
    async def endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        raise RuntimeError("boom")

    app = Starlette(routes=[WebSocketRoute("/chat", endpoint)])

    await _connect(app, "/chat?ticket=secret-ticket&api_key=secret-key")

    output = log.getvalue()
    assert "RuntimeError" in output
    assert "secret" not in output

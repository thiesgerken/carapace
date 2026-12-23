"""Sending to the WebSocket of an open client. One that stops reading is dropped: whoever sends waits for it."""

from __future__ import annotations

import asyncio

from fastapi import WebSocket, WebSocketDisconnect
from loguru import logger
from pydantic import BaseModel
from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol

# A send waits once 64 KiB are unsent, until 16 KiB are left. A phone that reads those 48 KiB in 5 seconds gets
# 80 kbit/s, less than a bad mobile connection has. Dropping one that is slower costs a reconnect, waiting longer
# holds up the running turn and its Stop for everyone.
SEND_TIMEOUT_SECONDS = 5.0

_ASGI_EXTENSION = "carapace.abort"


class AbortableWebSocketProtocol(WebSocketsSansIOProtocol):
    """Offers the app what ASGI lacks: ending a connection at once. A normal close waits for the unsent data."""

    async def run_asgi(self) -> None:
        self.scope["extensions"][_ASGI_EXTENSION] = {"abort": self.transport.abort}
        await super().run_asgi()


async def send(websocket: WebSocket, message: BaseModel) -> None:
    """Send *message*; a client that doesn't take it in time is disconnected, like one that went away."""
    try:
        async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
            await websocket.send_json(message.model_dump(mode="json"))
    except TimeoutError:
        # Only the path: the query can carry a ticket or an API key.
        logger.warning(f"Dropping {websocket.url.path}: the client did not read for {SEND_TIMEOUT_SECONDS:g} s")
        websocket.scope["extensions"][_ASGI_EXTENSION]["abort"]()
        raise WebSocketDisconnect(code=1006) from None

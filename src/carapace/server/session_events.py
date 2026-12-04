"""Live session list: every status change of a session goes to its owner's open clients."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, WebSocket
from loguru import logger
from pydantic import BaseModel

from ..auth import UserIdentity
from .auth import verify_ws_token
from .sessions import SessionInfo, session_info
from .state import server_module

server = server_module()

router = APIRouter()


class SessionUpserted(BaseModel):
    """A session's list row as it is now: metadata and status, never messages."""

    type: Literal["session_upserted"] = "session_upserted"
    session: SessionInfo


class SessionEventHub:
    """Per-user fan-out to open session list sockets.

    In-process, like the engine state the statuses come from: one server replica holds it all.
    """

    def __init__(self) -> None:
        self._queues: dict[str, set[asyncio.Queue[SessionUpserted]]] = {}

    @contextmanager
    def subscribe(self, user: str) -> Generator[asyncio.Queue[SessionUpserted]]:
        queue: asyncio.Queue[SessionUpserted] = asyncio.Queue()
        self._queues.setdefault(user, set()).add(queue)
        try:
            yield queue
        finally:
            queues = self._queues[user]
            queues.discard(queue)
            if not queues:
                del self._queues[user]

    def has_subscribers(self, user: str) -> bool:
        return user in self._queues

    def publish(self, user: str, event: SessionUpserted) -> None:
        for queue in self._queues.get(user, ()):
            queue.put_nowait(event)


hub = SessionEventHub()


def publish_session_change(session_id: str) -> None:
    session_mgr = server._engine.session_mgr
    state = session_mgr.load_state(session_id)
    if state is None:  # deleted while its turn wound down
        return
    owner = session_mgr.load_meta(session_id).user
    if hub.has_subscribers(owner):
        hub.publish(owner, SessionUpserted(session=session_info(state)))


async def _forward(websocket: WebSocket, queue: asyncio.Queue[SessionUpserted]) -> None:
    while True:
        event = await queue.get()
        try:
            await websocket.send_json(event.model_dump(mode="json"))
        except Exception as exc:
            # The client went away; the receive loop sees the disconnect and ends the socket.
            logger.debug(f"Session list send failed: {exc}")
            return


@router.websocket("/sessions/events")
async def session_events_ws(websocket: WebSocket, user: Annotated[UserIdentity, Depends(verify_ws_token)]) -> None:
    """Pushes only: a client loads the list itself on (re)connect, so events it missed don't matter."""
    await websocket.accept()
    with hub.subscribe(user.username) as queue:
        sender = asyncio.create_task(_forward(websocket, queue))
        try:
            while (await websocket.receive())["type"] != "websocket.disconnect":
                pass
        finally:
            sender.cancel()

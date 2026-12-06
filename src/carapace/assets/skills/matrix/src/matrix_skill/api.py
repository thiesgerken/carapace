"""The few client-server API calls the skill makes, as the user's own account."""

from __future__ import annotations

import difflib
import json
import os
import subprocess
import uuid
from collections.abc import Generator
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel


class MatrixError(Exception):
    """A failed call, worded for the agent."""


class Event(BaseModel):
    type: str
    content: dict[str, Any]
    sender: str
    event_id: str
    origin_server_ts: int
    state_key: str | None = None
    unsigned: dict[str, Any] = {}


class Events(BaseModel):
    events: list[Event] = []


class UnreadNotifications(BaseModel):
    notification_count: int = 0


class JoinedRoom(BaseModel):
    state: Events = Events()
    timeline: Events = Events()
    unread_notifications: UnreadNotifications = UnreadNotifications()


class Rooms(BaseModel):
    join: dict[str, JoinedRoom] = {}


class Sync(BaseModel):
    rooms: Rooms = Rooms()


class CcredAuth(httpx.Auth):
    """Bearer auth with a short-lived access token from `ccred`; one fresh token after a 401.

    The refresh token stays with Carapace: `ccred get --access-token` returns only the access token.
    """

    def __init__(self, vault_path: str) -> None:
        self._vault_path = vault_path
        self._current: str | None = None

    def _token(self, *, refresh: bool) -> str:
        command = ["ccred", "get", self._vault_path, "--access-token", *(["--refresh"] if refresh else [])]
        done = subprocess.run(command, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise MatrixError(f"no access token for {self._vault_path}: {done.stderr.strip()}")
        return done.stdout.strip()

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        if self._current is None:
            self._current = self._token(refresh=False)
        request.headers["Authorization"] = f"Bearer {self._current}"
        response = yield request
        if response.status_code == 401:
            self._current = self._token(refresh=True)
            request.headers["Authorization"] = f"Bearer {self._current}"
            yield request


def _q(path_part: str) -> str:
    """Room and event IDs start with `!` and `$` and carry a `:`, all escaped in a path."""
    return quote(path_part, safe="")


class Homeserver:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    @classmethod
    def from_env(cls) -> Homeserver:
        """The homeserver of the skill's `MATRIX_URL` setting, with the token of its `MATRIX_OAUTH` slot."""
        base_url = os.environ["MATRIX_URL"].rstrip("/") + "/_matrix/client/v3/"
        return cls(httpx.Client(base_url=base_url, auth=CcredAuth(os.environ["MATRIX_OAUTH"]), timeout=60))

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self._client.request(method, path, **kwargs)
        if response.is_error:
            try:
                body = response.json()
                detail = f"{body['errcode']}: {body.get('error', '')}"
            except (ValueError, KeyError, TypeError):
                detail = response.text[:200]
            raise MatrixError(f"{method} {path} failed with {response.status_code}: {detail}")
        return response.json()

    def whoami(self) -> str:
        return self._call("GET", "account/whoami")["user_id"]

    def sync(self, *, timeline_limit: int) -> Sync:
        """A one-shot initial sync of every joined room's full state and latest timeline events.

        Nothing is stored, so every call is an initial sync. It leaves the user's presence alone: the default
        would set it to online, which bridges may pass on.
        """
        # ponytail: full state per room on every call; a stored since-token and lazy members if that gets slow.
        sync_filter = {
            "presence": {"not_types": ["*"]},
            "account_data": {"not_types": ["*"]},
            "room": {
                "timeline": {"limit": timeline_limit},
                "ephemeral": {"not_types": ["*"]},
                "account_data": {"not_types": ["*"]},
            },
        }
        params = {"filter": json.dumps(sync_filter), "timeout": 0, "set_presence": "offline"}
        return Sync.model_validate(self._call("GET", "sync", params=params))

    def state(self, room_id: str) -> list[Event]:
        """The room's state, after checking it is a joined room: every command looks a room up through here."""
        joined = self._call("GET", "joined_rooms")["joined_rooms"]
        if room_id not in joined:
            # Agents retype long opaque IDs and slip a character; the homeserver would only say "not in room".
            close = difflib.get_close_matches(room_id, joined, n=1, cutoff=0.9)
            hint = f": did you mean '{close[0]}'?" if close else ": `matrix-rx rooms` lists them"
            raise MatrixError(f"{room_id} is not a joined room{hint}")
        return [Event.model_validate(event) for event in self._call("GET", f"rooms/{_q(room_id)}/state")]

    def messages(self, room_id: str, *, limit: int, before: str | None) -> list[Event]:
        """The `limit` latest events, or those before the event `before`, oldest first."""
        params: dict[str, Any] = {"dir": "b", "limit": limit}
        if before is not None:
            params["from"] = self._context(room_id, before, limit=0)["start"]
        chunk = self._call("GET", f"rooms/{_q(room_id)}/messages", params=params)["chunk"]
        return [Event.model_validate(event) for event in reversed(chunk)]

    def around(self, room_id: str, event_id: str, *, limit: int) -> list[Event]:
        """The event with about `limit` events around it, half before and half after, oldest first."""
        context = self._context(room_id, event_id, limit=limit)
        events = [*reversed(context["events_before"]), context["event"], *context["events_after"]]
        return [Event.model_validate(event) for event in events]

    def _context(self, room_id: str, event_id: str, *, limit: int) -> dict[str, Any]:
        return self._call("GET", f"rooms/{_q(room_id)}/context/{_q(event_id)}", params={"limit": limit})

    def send_text(self, room_id: str, text: str, *, reply_to: str | None) -> str:
        content: dict[str, Any] = {"msgtype": "m.text", "body": text}
        if reply_to is not None:
            content["m.relates_to"] = {"m.in_reply_to": {"event_id": reply_to}}
        return self._send(room_id, "m.room.message", content)

    def send_reaction(self, room_id: str, event_id: str, key: str) -> str:
        content = {"m.relates_to": {"rel_type": "m.annotation", "event_id": event_id, "key": key}}
        return self._send(room_id, "m.reaction", content)

    def _send(self, room_id: str, event_type: str, content: dict[str, Any]) -> str:
        # A fresh transaction ID per call: the process sends once, so there is no retry to deduplicate.
        path = f"rooms/{_q(room_id)}/send/{event_type}/{uuid.uuid4().hex}"
        return self._call("PUT", path, json=content)["event_id"]

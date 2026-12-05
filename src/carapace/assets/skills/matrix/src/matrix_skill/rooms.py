"""What the commands show: a room from its state events, and messages as one line each."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from typing import Any

from .api import Event, MatrixError

_ATTACHMENTS = {"m.image": "image", "m.file": "file", "m.video": "video", "m.audio": "audio"}


@dataclass(frozen=True)
class Room:
    room_id: str
    me: str
    # The latest event of each (type, state key).
    state: dict[tuple[str, str], Event]

    @classmethod
    def from_events(cls, room_id: str, events: list[Event], me: str) -> Room:
        """A room's state from its state events and any state events among its timeline, in order."""
        return cls(room_id, me, {(e.type, e.state_key): e for e in events if e.state_key is not None})

    def _content(self, event_type: str, state_key: str = "") -> dict[str, Any]:
        event = self.state.get((event_type, state_key))
        return event.content if event else {}

    @cached_property
    def _bridge(self) -> dict[str, Any]:
        return next((event.content for (kind, _), event in self.state.items() if kind == "m.bridge"), {})

    @property
    def network(self) -> str:
        return self._bridge["protocol"]["id"] if self._bridge else "native"

    @cached_property
    def members(self) -> dict[str, str]:
        """Joined and invited users with their display names, without the user and the bridge bot."""
        return {
            user_id: event.content.get("displayname") or user_id
            for (kind, user_id), event in self.state.items()
            if kind == "m.room.member"
            and event.content.get("membership") in ("join", "invite")
            and user_id not in (self.me, self._bridge.get("bridgebot"))
        }

    @property
    def is_space(self) -> bool:
        return self._content("m.room.create").get("type") == "m.space"

    @property
    def encrypted(self) -> bool:
        return ("m.room.encryption", "") in self.state

    @property
    def direct(self) -> bool:
        return len(self.members) == 1

    @property
    def bridge_management(self) -> bool:
        """Only the bridge bot is there besides the user: the room to command the bridge in."""
        bot = self._bridge.get("bridgebot")
        return bot is not None and not self.members and self._content("m.room.member", bot).get("membership") == "join"

    @property
    def name(self) -> str:
        return (
            self._content("m.room.name").get("name")
            or self._content("m.room.canonical_alias").get("alias")
            or ", ".join(sorted(self.members.values())[:5])
            or (self.sender(self._bridge["bridgebot"]) if self.bridge_management else self.room_id)
        )

    def sender(self, user_id: str) -> str:
        if user_id == self.me:
            return "Me"
        return self._content("m.room.member", user_id).get("displayname") or user_id

    def refuse_if_encrypted(self) -> None:
        if self.encrypted:
            raise MatrixError(f"{self.name} ({self.room_id}) is encrypted: the skill cannot read or send there")


@dataclass(frozen=True)
class Message:
    event: Event
    # The content the message shows, its latest edit applied.
    content: dict[str, Any]


def messages(events: list[Event]) -> list[Message]:
    """The messages among the events, oldest first: edits applied, redacted ones and edit events left out."""
    edits = {
        e.content["m.relates_to"]["event_id"]: e.content["m.new_content"]
        for e in events
        if _relation(e) == "m.replace" and "m.new_content" in e.content
    }
    return [
        Message(event, edits.get(event.event_id) or _bundled_edit(event) or event.content)
        for event in events
        if event.type in ("m.room.message", "m.sticker")
        and _relation(event) != "m.replace"
        and "redacted_because" not in event.unsigned
        and "body" in event.content
    ]


def _relation(event: Event) -> str | None:
    return event.content.get("m.relates_to", {}).get("rel_type")


def _bundled_edit(event: Event) -> dict[str, Any] | None:
    """The latest edit, which the server bundles with the event even when it lies outside the window."""
    edit = event.unsigned.get("m.relations", {}).get("m.replace")
    return edit["content"].get("m.new_content") if edit else None


def line(message: Message, room: Room) -> str:
    """`[time] sender: text  (event id)`."""
    event = message.event
    return f"[{timestamp(event.origin_server_ts)}] {room.sender(event.sender)}: {text(message)}  ({event.event_id})"


def timestamp(origin_server_ts: int) -> str:
    return datetime.fromtimestamp(origin_server_ts / 1000).strftime("%Y-%m-%d %H:%M")


def text(message: Message) -> str:
    content = message.content
    body: str = content["body"]
    reply_to = message.event.content.get("m.relates_to", {}).get("m.in_reply_to", {}).get("event_id")
    if message.event.type == "m.sticker":
        shown = f"[sticker] {body}"
    elif kind := _ATTACHMENTS.get(content.get("msgtype", "")):
        size = content.get("info", {}).get("size")
        shown = f"[{kind}] {content.get('filename') or body}" + (f" ({_size(size)})" if size else "")
    else:
        shown = _without_reply_fallback(body) if reply_to else body
        if content.get("msgtype") == "m.emote":
            shown = f"* {shown}"
    shown = " ⏎ ".join(shown.splitlines())
    return f"(reply to {reply_to}) {shown}" if reply_to else shown


def _without_reply_fallback(body: str) -> str:
    """Older clients and bridges quote the replied-to message as leading `> ` lines and a blank line."""
    lines = body.splitlines()
    while lines and lines[0].startswith(">"):
        lines.pop(0)
    return "\n".join(lines).lstrip("\n")


def _size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024**2:
        return f"{size / 1024:.1f} KB"
    if size < 1024**3:
        return f"{size / 1024**2:.1f} MB"
    return f"{size / 1024**3:.1f} GB"

"""What the commands show: a room from its state events, and messages as one line each."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from .api import Event, MatrixError

_ATTACHMENTS = {"m.image": "image", "m.file": "file", "m.video": "video", "m.audio": "audio"}
# A reaction's key is free text from whoever reacted, mostly one emoji.
_MAX_KEY = 16


class _Protocol(BaseModel):
    id: str


class _BridgeInfo(BaseModel):
    bridgebot: str
    protocol: _Protocol


def _bridge_info(event: Event) -> _BridgeInfo | None:
    """An `m.bridge` event's content. Any room admin can set one, so a malformed one counts as none."""
    if event.type != "m.bridge":
        return None
    try:
        return _BridgeInfo.model_validate(event.content)
    except ValidationError:
        return None


def bridge_bots(events: list[Event]) -> dict[str, str]:
    """Each bridge bot of the `m.bridge` events with its network: portal rooms carry them, management rooms may not."""
    return {info.bridgebot: info.protocol.id for event in events if (info := _bridge_info(event))}


@dataclass(frozen=True)
class Room:
    room_id: str
    me: str
    # The latest event of each (type, state key).
    state: dict[tuple[str, str], Event]
    # The bridge bots known, this room's own among them, with their networks.
    bots: dict[str, str]

    @classmethod
    def from_events(cls, room_id: str, events: list[Event], me: str, bots: dict[str, str] | None = None) -> Room:
        """A room's state from its state events and any state events among its timeline, in order."""
        state = {(e.type, e.state_key): e for e in events if e.state_key is not None}
        return cls(room_id, me, state, (bots or {}) | bridge_bots(list(state.values())))

    def _content(self, event_type: str, state_key: str = "") -> dict[str, Any]:
        event = self.state.get((event_type, state_key))
        return event.content if event else {}

    @cached_property
    def _joined(self) -> list[str]:
        return [
            user_id
            for (kind, user_id), event in self.state.items()
            if kind == "m.room.member" and event.content.get("membership") in ("join", "invite") and user_id != self.me
        ]

    @property
    def network(self) -> str:
        bridge = next((info for event in self.state.values() if (info := _bridge_info(event))), None)
        if bridge is not None:
            return bridge.protocol.id
        return self.bots[self._joined[0]] if self.bridge_management else "native"

    @cached_property
    def members(self) -> dict[str, str]:
        """Joined and invited users with their display names, without the user and bridge bots."""
        return {user_id: self._display_name(user_id) for user_id in self._joined if user_id not in self.bots}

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
        """Only a bridge bot is there besides the user: the room to command the bridge in."""
        return len(self._joined) == 1 and self._joined[0] in self.bots

    @property
    def name(self) -> str:
        return _one_line(
            self._content("m.room.name").get("name")
            or self._content("m.room.canonical_alias").get("alias")
            or ", ".join(sorted(self.members.values())[:5])
            or (self._display_name(self._joined[0]) if self.bridge_management else self.room_id)
        )

    def sender(self, user_id: str) -> str:
        if user_id == self.me:
            return "Me"
        name = self._display_name(user_id)
        # Anyone can call themselves "Me"; only the user's own lines may read like theirs.
        return f"{name} ({user_id})" if name.strip().casefold() == "me" else name

    def reactor(self, user_id: str) -> str:
        """A reactor in the reactions bracket: a name that could pass for its separators or for the user shows as the
        user ID instead."""
        name = self.sender(user_id)
        if user_id == self.me:
            return name
        return user_id if any(_looks_like_markup(word) for word in name.split()) else name

    def _display_name(self, user_id: str) -> str:
        return _one_line(self._content("m.room.member", user_id).get("displayname") or user_id)

    def refuse_if_encrypted(self) -> None:
        if self.encrypted:
            raise MatrixError(f"{self.name} ({self.room_id}) is encrypted: the skill cannot read or send there")


def _one_line(untrusted: str) -> str:
    """Names and bodies come from other people: a line break in them must not start a fake line of output."""
    return " ⏎ ".join(untrusted.splitlines())


class _Info(BaseModel):
    size: int | None = None


class MessageContent(BaseModel):
    """The part of a message's content it shows. Any member writes it: a message whose content does not fit is left
    out instead of failing the whole listing."""

    body: str
    msgtype: str | None = None
    filename: str | None = None
    info: _Info = _Info()


class _InReplyTo(BaseModel):
    event_id: str


class _Relation(BaseModel):
    """An event's `m.relates_to`. Any member writes it: a malformed one counts as none."""

    rel_type: str | None = None
    event_id: str | None = None
    key: str | None = None
    in_reply_to: _InReplyTo | None = Field(default=None, alias="m.in_reply_to")


def _relation(event: Event) -> _Relation:
    try:
        return _Relation.model_validate(event.content.get("m.relates_to", {}))
    except ValidationError:
        return _Relation()


def _content(raw: Any) -> MessageContent | None:
    try:
        return MessageContent.model_validate(raw)
    except ValidationError:
        return None


@dataclass(frozen=True)
class Message:
    event: Event
    # What the message shows, its latest edit applied.
    content: MessageContent
    reply_to: str | None
    # The reactions within the loaded events: each key with who reacted with it, in order.
    reactions: dict[str, list[str]]


def messages(events: list[Event]) -> list[Message]:
    """The messages among the events, oldest first: edits and reactions applied, redacted ones, edits and reactions
    left out as events of their own."""
    edits: dict[tuple[str, str], MessageContent] = {}
    # The server bundles no reactions the way it does edits, so those outside the window are not seen.
    reactions: dict[str, dict[str, list[str]]] = {}
    for e in events:
        relation = _relation(e)
        if relation.event_id is None or "redacted_because" in e.unsigned:
            continue
        if e.type == "m.room.message" and relation.rel_type == "m.replace":
            # Only the sender of a message may edit it; the server checks that for the edits it bundles.
            if new_content := _content(e.content.get("m.new_content")):
                edits[(relation.event_id, e.sender)] = new_content
        elif e.type == "m.reaction" and relation.rel_type == "m.annotation" and relation.key is not None:
            senders = reactions.setdefault(relation.event_id, {}).setdefault(relation.key, [])
            if e.sender not in senders:
                senders.append(e.sender)
    shown = []
    for event in events:
        relation = _relation(event)
        if (
            event.type not in ("m.room.message", "m.sticker")
            or relation.rel_type == "m.replace"
            or "redacted_because" in event.unsigned
        ):
            continue
        content = edits.get((event.event_id, event.sender)) or _bundled_edit(event) or _content(event.content)
        if content is not None:
            reply_to = relation.in_reply_to.event_id if relation.in_reply_to else None
            shown.append(Message(event, content, reply_to, reactions.get(event.event_id, {})))
    return shown


def _bundled_edit(event: Event) -> MessageContent | None:
    """The latest edit, which the server bundles with the event even when it lies outside the window."""
    edit = event.unsigned.get("m.relations", {}).get("m.replace")
    return _content(edit["content"].get("m.new_content")) if edit else None


def line(message: Message, room: Room) -> str:
    """`[time] sender: text  [👍 Me, ❤️ Ben & Ann]  (event id)`."""
    return f"{preview(message, room, text(message))}  ({message.event.event_id})"


def preview(message: Message, room: Room, shown: str) -> str:
    """`[time] sender: shown  [reactions]`, the message without its event ID."""
    event = message.event
    reacted = ", ".join(
        f"{_key(key)} {' & '.join(room.reactor(user_id) for user_id in senders)}"
        for key, senders in message.reactions.items()
    )
    return f"[{timestamp(event.origin_server_ts)}] {room.sender(event.sender)}: {shown}" + (
        f"  [{reacted}]" if reacted else ""
    )


def _key(key: str) -> str:
    """A reaction key as the bracket shows it: one that could pass for the bracket's own parts is quoted."""
    key = _one_line(key)
    key = key if len(key) <= _MAX_KEY else key[: _MAX_KEY - 1] + "…"
    return json.dumps(key, ensure_ascii=False) if _looks_like_markup(key) else key


def _looks_like_markup(text: str) -> bool:
    """Whether *text* holds a separator of the reactions bracket, or a word that reads as the user."""
    return any(char.isspace() or char in ',&[]"' for char in text) or text.casefold() == "me"


def timestamp(origin_server_ts: int) -> str:
    return datetime.fromtimestamp(origin_server_ts / 1000).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def text(message: Message) -> str:
    content = message.content
    if message.event.type == "m.sticker":
        shown = f"[sticker] {content.body}"
    elif kind := _ATTACHMENTS.get(content.msgtype or ""):
        size = content.info.size
        shown = f"[{kind}] {content.filename or content.body}" + (f" ({_size(size)})" if size else "")
    else:
        shown = _without_reply_fallback(content.body) if message.reply_to else content.body
        if content.msgtype == "m.emote":
            shown = f"* {shown}"
    shown = _one_line(shown)
    return f"(reply to {message.reply_to}) {shown}" if message.reply_to else shown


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

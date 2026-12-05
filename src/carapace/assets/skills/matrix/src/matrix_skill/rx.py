"""matrix-rx: read rooms and messages. Never sends, and sets no read receipts or markers."""

from __future__ import annotations

import argparse
import sys

from .api import Homeserver, JoinedRoom, MatrixError
from .rooms import Message, Room, bridge_bots, line, messages, preview, text

# Enough timeline per room for the last message to be among it, past reactions and state changes.
_PREVIEW_WINDOW = 20


def run(server: Homeserver, argv: list[str]) -> str:
    parser = argparse.ArgumentParser(prog="matrix-rx", description="Read Matrix rooms and messages.")
    commands = parser.add_subparsers(dest="command", required=True)
    rooms = commands.add_parser("rooms", help="joined rooms, most recently active first")
    rooms.add_argument("--query", help="only rooms whose name or a member's display name contains this text")
    rooms.add_argument("--limit", type=int, default=20)
    history = commands.add_parser("messages", help="a room's messages, oldest first")
    history.add_argument("room", help="the room ID")
    history.add_argument("--limit", type=int, default=20)
    window = history.add_mutually_exclusive_group()
    window.add_argument("--before", metavar="EVENT", help="the messages before this event")
    window.add_argument("--around", metavar="EVENT", help="the messages around this event")
    feed = commands.add_parser("feed", help="the latest messages across all rooms, oldest first")
    feed.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)

    match args.command:
        case "rooms":
            return _rooms(server, query=args.query, limit=args.limit)
        case "messages":
            return _messages(server, args.room, limit=args.limit, before=args.before, around=args.around)
        case _:
            return _feed(server, limit=args.limit)


def _joined(server: Homeserver, *, timeline_limit: int) -> list[tuple[Room, JoinedRoom]]:
    me = server.whoami()
    synced = server.sync(timeline_limit=timeline_limit).rooms.join
    # A management room need not carry an `m.bridge` event of its own: its bot is known from the portals.
    bots = bridge_bots([event for room in synced.values() for event in room.state.events + room.timeline.events])
    joined = [
        (Room.from_events(room_id, room.state.events + room.timeline.events, me, bots), room)
        for room_id, room in synced.items()
    ]
    return [(room, synced) for room, synced in joined if not room.is_space]


def _rooms(server: Homeserver, *, query: str | None, limit: int) -> str:
    joined = _joined(server, timeline_limit=_PREVIEW_WINDOW)
    if query is not None:
        needle = query.casefold()
        joined = [
            (room, synced)
            for room, synced in joined
            if any(needle in name.casefold() for name in (room.name, *room.members.values()))
        ]
    joined.sort(key=lambda pair: _last_activity(pair[1]), reverse=True)
    return "\n".join(_room_line(room, synced) for room, synced in joined[:limit]) or "No rooms."


def _last_activity(synced: JoinedRoom) -> int:
    # A reaction to an old message does not make the room recent, but a window of nothing but reactions does not
    # make it look dead either.
    events = synced.timeline.events
    newest = max((e.origin_server_ts for e in events), default=0)
    return max((e.origin_server_ts for e in events if e.type != "m.reaction"), default=newest)


def _room_line(room: Room, synced: JoinedRoom) -> str:
    tags = [room.network, "direct" if room.direct else "group"]
    if unread := synced.unread_notifications.notification_count:
        tags.append(f"{unread} unread")
    if room.encrypted:
        tags.append("encrypted")
    if room.bridge_management:
        tags.append("bridge-management")
    shown = f"{room.room_id}  {room.name}  ({', '.join(tags)})"
    if recent := messages(synced.timeline.events):
        last = recent[-1]
        shortened = text(last)
        shortened = shortened if len(shortened) <= 80 else shortened[:79] + "…"
        shown += f"  last: {preview(last, room, shortened)}"
    return shown


def _messages(server: Homeserver, room_id: str, *, limit: int, before: str | None, around: str | None) -> str:
    room = Room.from_events(room_id, server.state(room_id), server.whoami())
    room.refuse_if_encrypted()
    if around is not None:
        events = server.around(room_id, around, limit=limit)
    else:
        events = server.messages(room_id, limit=limit, before=before)
    lines = [line(message, room) for message in messages(events)]
    return "\n".join([f"# {room.name} ({room.network})", *lines] if lines else [f"# {room.name}: no messages"])


def _feed(server: Homeserver, *, limit: int) -> str:
    entries: list[tuple[Message, Room, bool]] = []
    # Reactions, edits and state changes take up timeline too: a wider window keeps a busy room's messages in it.
    for room, synced in _joined(server, timeline_limit=max(limit, _PREVIEW_WINDOW)):
        if room.encrypted:
            continue
        recent = messages(synced.timeline.events)
        # /sync counts a room's unread notifications but does not say which: the latest ones by others it is.
        by_others = [m.event.event_id for m in recent if m.event.sender != room.me]
        unread_count = synced.unread_notifications.notification_count
        unread_ids = set(by_others[-unread_count:]) if unread_count else set()
        entries += [(message, room, message.event.event_id in unread_ids) for message in recent]
    entries.sort(key=lambda entry: entry[0].event.origin_server_ts)
    return (
        "\n".join(
            f"{room.name} ({room.room_id}) | {line(message, room)}{'  [unread]' if unread else ''}"
            for message, room, unread in entries[-limit:]
        )
        or "No messages."
    )


def main() -> None:
    try:
        print(run(Homeserver.from_env(), sys.argv[1:]))
    except MatrixError as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)

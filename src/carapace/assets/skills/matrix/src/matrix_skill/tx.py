"""matrix-tx: send a text message or a reaction as the user."""

from __future__ import annotations

import argparse
import sys

from .api import Homeserver, MatrixError
from .rooms import Room


def run(server: Homeserver, argv: list[str]) -> str:
    parser = argparse.ArgumentParser(prog="matrix-tx", description="Send Matrix messages and reactions as the user.")
    commands = parser.add_subparsers(dest="command", required=True)
    send = commands.add_parser("send", help="send a plain text message")
    react = commands.add_parser("react", help="react to a message with an emoji")
    for command in (send, react):
        command.add_argument("--room", required=True, help="the room ID")
        command.add_argument(
            "--name",
            required=True,
            help="the room's name, or the other member's display name in a direct chat, as `matrix-rx rooms` shows it",
        )
    send.add_argument("--text", required=True)
    send.add_argument("--reply-to", metavar="EVENT", help="the event ID of the message to reply to")
    react.add_argument("--event", required=True, help="the event ID of the message to react to")
    react.add_argument("--key", required=True, help="the reaction, usually one emoji")
    args = parser.parse_args(argv)

    room = _recipient(server, args.room, args.name)
    if args.command == "send":
        event_id = server.send_text(args.room, args.text, reply_to=args.reply_to)
        return f"Sent to {room.name} ({args.room}): {event_id}"
    event_id = server.send_reaction(args.room, args.event, args.key)
    return f"Reacted {args.key} to {args.event} in {room.name} ({args.room}): {event_id}"


def _recipient(server: Homeserver, room_id: str, name: str) -> Room:
    """The room, if it is not encrypted and *name* is what `matrix-rx rooms` calls it."""
    room = Room.from_events(room_id, server.state(room_id), server.whoami())
    room.refuse_if_encrypted()
    # A bare room ID tells neither the user nor the sentinel who gets the message.
    names = {room.name, *(room.members.values() if room.direct else ())}
    if name.casefold() not in {known.casefold() for known in names}:
        raise MatrixError(f"{room_id} is {room.name!r}, not {name!r}: nothing sent")
    return room


def main() -> None:
    try:
        print(run(Homeserver.from_env(), sys.argv[1:]))
    except MatrixError as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)

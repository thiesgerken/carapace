"""matrix-tx: send a text message as the user."""

from __future__ import annotations

import argparse
import sys

from .api import Homeserver, MatrixError
from .rooms import Room


def run(server: Homeserver, argv: list[str]) -> str:
    parser = argparse.ArgumentParser(prog="matrix-tx", description="Send Matrix messages as the user.")
    commands = parser.add_subparsers(dest="command", required=True)
    send = commands.add_parser("send", help="send a plain text message")
    send.add_argument("--room", required=True, help="the room ID")
    send.add_argument(
        "--name",
        required=True,
        help="the room's name, or the other member's display name in a direct chat, as `matrix-rx rooms` shows it",
    )
    send.add_argument("--text", required=True)
    send.add_argument("--reply-to", metavar="EVENT", help="the event ID of the message to reply to")
    args = parser.parse_args(argv)

    room = Room.from_events(args.room, server.state(args.room), server.whoami())
    room.refuse_if_encrypted()
    # A bare room ID tells neither the user nor the sentinel who gets the message.
    names = {room.name, *(room.members.values() if room.direct else ())}
    if args.name.casefold() not in {name.casefold() for name in names}:
        raise MatrixError(f"{args.room} is {room.name!r}, not {args.name!r}: nothing sent")
    event_id = server.send_text(args.room, args.text, reply_to=args.reply_to)
    return f"Sent to {room.name} ({args.room}): {event_id}"


def main() -> None:
    try:
        print(run(Homeserver.from_env(), sys.argv[1:]))
    except MatrixError as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)

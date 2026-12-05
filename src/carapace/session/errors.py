"""Why the engine refuses a session action; the HTTP layer maps each to its status."""

from __future__ import annotations


class SessionConflictError(Exception):
    """The action does not fit the session's current state: a turn runs, none runs, it is archived."""


class UnknownTargetError(LookupError):
    """What the action names does not exist (any more): an approval request, a turn to reset to."""

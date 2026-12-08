"""Replacing the credential values a session's sandbox received in what its tools return (docs/credentials.md)."""

from __future__ import annotations

import base64
import json
import re
from collections import defaultdict
from typing import Any
from urllib.parse import quote

from ..models.credentials import CredentialValueKind

# Shorter values are left alone, whatever their kind: a JSON item's short strings are flags and types, and any short
# value would be replaced wherever its few characters happen to occur.
_MIN_VALUE_CHARS = 8
# Keys of a JSON item whose values are not secret: the login name, where the item is used, and the item's own
# metadata (a Bitwarden item's id is the vault path's last part, its name what the agent searches for).
_PUBLIC_JSON_KEYS = frozenset(
    {"username", "uris", "uri", "id", "name", "object", "folderId", "organizationId", "collectionIds"}
)


def _is_public_key(key: str) -> bool:
    """Whether *key* names a value that is not secret; the item's timestamps all end in ``Date``."""
    return key in _PUBLIC_JSON_KEYS or key.endswith("Date")


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def _secret_leaves(node: Any) -> list[str]:
    """The string leaves of a JSON item that are not under a public key."""
    match node:
        case str():
            return [node]
        case dict():
            return [leaf for key, value in node.items() if not _is_public_key(key) for leaf in _secret_leaves(value)]
        case list():
            return [leaf for value in node for leaf in _secret_leaves(value)]
        case _:
            return []


def _usernames(node: Any) -> list[str]:
    match node:
        case dict():
            own = [node["username"]] if isinstance(node.get("username"), str) and node["username"] else []
            return own + [name for value in node.values() for name in _usernames(value)]
        case list():
            return [name for value in node for name in _usernames(value)]
        case _:
            return []


class VendedCredentials:
    """The credential values the server handed to one session's sandbox, and the forms they are replaced in.

    Lives on the active session in memory only: after a restart or an unload it is empty until a credential is
    fetched again. Each value is matched raw, URL-encoded and base64-encoded, and with a known login name as
    base64 of ``user:password`` (HTTP Basic).
    """

    def __init__(self) -> None:
        self._secrets: defaultdict[str, set[str]] = defaultdict(set)
        self._usernames: defaultdict[str, set[str]] = defaultdict(set)
        # Every form to replace, with the vault path it stands for, and one pattern matching them all.
        self._forms: dict[str, str] = {}
        self._pattern: re.Pattern[str] | None = None

    def record(self, vault_path: str, kind: CredentialValueKind, value: str) -> None:
        """Note *value*, vended for *vault_path* in the representation *kind*."""
        match kind:
            case "password":
                secrets, usernames = [value], []
            case "login":
                secrets, usernames = [], [value]
            case "json":
                item = json.loads(value)
                secrets, usernames = _secret_leaves(item), _usernames(item)
        self._secrets[vault_path].update(secret for secret in secrets if len(secret) >= _MIN_VALUE_CHARS)
        self._usernames[vault_path].update(name for name in usernames if name)
        self._rebuild()

    def _rebuild(self) -> None:
        forms: dict[str, str] = {}
        for vault_path, secrets in self._secrets.items():
            for secret in secrets:
                basic = [_b64(f"{user}:{secret}") for user in self._usernames[vault_path]]
                forms.update(dict.fromkeys((secret, quote(secret, safe=""), _b64(secret), *basic), vault_path))
        self._forms = forms
        # Longest first: at any position the regex takes the first alternative that matches, so a value inside a
        # longer form leaves no pieces of the longer one.
        alternatives = sorted(forms, key=len, reverse=True)
        self._pattern = re.compile("|".join(map(re.escape, alternatives))) if alternatives else None

    def redact(self, text: str) -> str:
        """*text* with every known form replaced by ``[REDACTED:<vault path>]``, in one pass.

        One pass, so a marker is never searched again: a value that occurs in a vault path does not rewrite the
        marker naming it.
        """
        if self._pattern is None:
            return text
        return self._pattern.sub(lambda match: f"[REDACTED:{self._forms[match.group()]}]", text)

"""Replacing the credential values a session's sandbox received in what its tools return (docs/credentials.md)."""

from __future__ import annotations

import base64
import json
from collections import defaultdict
from typing import Any
from urllib.parse import quote

from ..models.credentials import CredentialValueKind

# A JSON item's shorter strings are flags, types and the like; redacting them would garble any output.
_MIN_JSON_LEAF_CHARS = 8
# Keys of a JSON item whose values are not secret: the login name and where the item is used.
_PUBLIC_JSON_KEYS = frozenset({"username", "uris", "uri"})


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def _secret_leaves(node: Any) -> list[str]:
    """The string leaves of a JSON item that count as secret: long enough, and not under a public key."""
    match node:
        case str() if len(node) >= _MIN_JSON_LEAF_CHARS:
            return [node]
        case dict():
            public = _PUBLIC_JSON_KEYS
            return [leaf for key, value in node.items() if key not in public for leaf in _secret_leaves(value)]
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
        # Every form to replace, longest first, with the vault path it stands for.
        self._forms: list[tuple[str, str]] = []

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
        self._secrets[vault_path].update(secret for secret in secrets if secret)
        self._usernames[vault_path].update(name for name in usernames if name)
        self._rebuild()

    def _rebuild(self) -> None:
        forms: dict[str, str] = {}
        for vault_path, secrets in self._secrets.items():
            for secret in secrets:
                basic = [_b64(f"{user}:{secret}") for user in self._usernames[vault_path]]
                forms.update(dict.fromkeys((secret, quote(secret, safe=""), _b64(secret), *basic), vault_path))
        self._forms = sorted(forms.items(), key=lambda form: len(form[0]), reverse=True)

    def redact(self, text: str) -> str:
        """*text* with every known form replaced by ``[REDACTED:<vault path>]``, the longest forms first."""
        # ponytail: one str.replace per form, fine for the few dozen forms a session holds; a single-pass matcher
        # (Aho-Corasick) only if sessions ever collect hundreds of values.
        for form, vault_path in self._forms:
            if form in text:
                text = text.replace(form, f"[REDACTED:{vault_path}]")
        return text

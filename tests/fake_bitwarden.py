"""A stand-in for `bw serve`, answering BitwardenBackend's requests from canned responses."""

from __future__ import annotations

import httpx


class FakeResponse:
    def __init__(self, *, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload
        self._request = httpx.Request("GET", "http://bitwarden.local")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("request failed", request=self._request, response=self)

    def json(self) -> dict:
        return self._payload


class FakeBitwardenClient:
    def __init__(self, responses: dict[str, FakeResponse]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, dict[str, str] | None]] = []
        self.closed = False

    async def get(self, path: str, params: dict[str, str] | None = None) -> FakeResponse:
        self.calls.append((path, params))
        key = path if params is None else f"{path}?search={params.get('search', '')}"
        return self._responses[key]

    async def aclose(self) -> None:
        self.closed = True

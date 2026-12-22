from __future__ import annotations

import re
from collections.abc import Callable, Mapping

import httpx
from pydantic import BaseModel, ValidationError

from .record import CatalogError, CatalogUnavailableError

_TIMEOUT_SECONDS = 20.0
# Far beyond any provider's catalog. Ends a listing whose cursor never does.
_MAX_PAGES = 50
_TEMPORARY_STATUS_CODES = {408, 429, 500, 502, 503, 504}


class _ErrorDetail(BaseModel):
    message: str


class _ErrorBody(BaseModel):
    error: _ErrorDetail


def _shown(url: str) -> str:
    """*url* without a user name and password, for messages."""
    return re.sub(r"//.*@", "//", url)


def _provider_message(response: httpx.Response, headers: Mapping[str, str]) -> str:
    """The reason in the error format that OpenAI, Anthropic, Google and most compatible servers share."""
    try:
        message = _ErrorBody.model_validate_json(response.content).error.message
    except ValidationError:
        return ""
    for value in headers.values():
        # A server can quote the key it got.
        message = message.replace(value.removeprefix("Bearer "), "…")
    return f": {message[:300]}"


async def fetch_listing[T: BaseModel](
    response_type: type[T],
    url: str,
    *,
    headers: Mapping[str, str],
    params: Mapping[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> T:
    """GET a provider's listing, with every way it can fail turned into a CatalogError."""
    # Before httpx sees them: its error message quotes the whole value, i.e. the key.
    if any(not (value.isascii() and value.isprintable()) or value != value.strip() for value in headers.values()):
        raise CatalogError("The API key has characters that can't be sent, e.g. a line break or a space at the end")
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS, transport=transport) as client:
            response = await client.get(url, headers=headers, params=params)
    except httpx.TimeoutException as exc:
        raise CatalogUnavailableError(f"{_shown(url)} did not answer within {_TIMEOUT_SECONDS:.0f} seconds") from exc
    except httpx.InvalidURL as exc:
        # Its message can quote a part of the password.
        raise CatalogError(f"{_shown(url)} is not a valid URL") from exc
    except httpx.HTTPError as exc:
        raise CatalogUnavailableError(f"{_shown(url)} is not reachable: {exc}") from exc
    if response.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
        raise CatalogError(f"{_shown(url)} rejected the API key (HTTP {response.status_code})")
    if response.status_code != httpx.codes.OK:
        error = CatalogUnavailableError if response.status_code in _TEMPORARY_STATUS_CODES else CatalogError
        raise error(f"{_shown(url)} answered with HTTP {response.status_code}{_provider_message(response, headers)}")
    try:
        return response_type.model_validate_json(response.content)
    except ValidationError as exc:
        raise CatalogError(
            f"{_shown(url)} did not answer with a model list. Check the base URL and the provider type."
        ) from exc


async def fetch_paged_listing[T: BaseModel](
    response_type: type[T],
    url: str,
    *,
    headers: Mapping[str, str],
    params: Mapping[str, str],
    next_page: Callable[[T], Mapping[str, str] | None],
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[T]:
    """All pages of a listing. *next_page* names the parameters that lead to the page after the given one."""
    pages: list[T] = []
    cursor: Mapping[str, str] | None = {}
    while cursor is not None:
        if len(pages) == _MAX_PAGES:
            raise CatalogError(f"{_shown(url)} did not come to an end after {_MAX_PAGES} pages")
        page = await fetch_listing(
            response_type, url, headers=headers, params={**params, **cursor}, transport=transport
        )
        pages.append(page)
        cursor = next_page(page)
    return pages

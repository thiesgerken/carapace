from __future__ import annotations

from collections.abc import Mapping

import httpx
from pydantic import BaseModel, ValidationError

from .record import CatalogError

_TIMEOUT_SECONDS = 20.0


async def fetch_listing[T: BaseModel](
    response_type: type[T],
    url: str,
    *,
    headers: Mapping[str, str],
    transport: httpx.AsyncBaseTransport | None = None,
) -> T:
    """GET a provider's listing, with every way it can fail turned into a CatalogError."""
    # Before httpx sees them: its error message quotes the whole value, i.e. the key.
    if any(not (value.isascii() and value.isprintable()) or value != value.strip() for value in headers.values()):
        raise CatalogError("The API key has characters that can't be sent, e.g. a line break or a space at the end")
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS, transport=transport) as client:
            response = await client.get(url, headers=headers)
    except httpx.TimeoutException as exc:
        raise CatalogError(f"{url} did not answer within {_TIMEOUT_SECONDS:.0f} seconds") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise CatalogError(f"{url} is not reachable: {exc}") from exc
    if response.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
        raise CatalogError(f"{url} rejected the API key (HTTP {response.status_code})")
    if response.status_code != httpx.codes.OK:
        raise CatalogError(f"{url} answered with HTTP {response.status_code}")
    try:
        return response_type.model_validate_json(response.content)
    except ValidationError as exc:
        raise CatalogError(
            f"{url} did not answer with a model list. Check the base URL and the provider type."
        ) from exc

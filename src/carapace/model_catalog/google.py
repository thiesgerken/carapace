from __future__ import annotations

import httpx
from pydantic import BaseModel, Field

from .http import fetch_paged_listing
from .record import CatalogModel, ModelKind

_URL = "https://generativelanguage.googleapis.com/v1beta/models"


class _Model(BaseModel):
    name: str
    input_token_limit: int | None = Field(default=None, alias="inputTokenLimit")
    methods: list[str] = Field(default=[], alias="supportedGenerationMethods")
    thinking: bool | None = None


class _Models(BaseModel):
    # An empty page has no "models" at all.
    models: list[_Model] = []
    next_page_token: str | None = Field(default=None, alias="nextPageToken")


def _kind(model: _Model) -> ModelKind | None:
    if not model.methods:
        return None
    # Also the method of image and speech models, which the listing does not tell apart from chat models.
    if "generateContent" in model.methods:
        return ModelKind.chat
    return ModelKind.embedding if "embedContent" in model.methods else ModelKind.other


def _catalog_model(model: _Model) -> CatalogModel:
    return CatalogModel(
        name=model.name.removeprefix("models/"),
        kind=_kind(model),
        context_window=model.input_token_limit or None,
        thinking=model.thinking,
    )


async def fetch_google_catalog(
    api_key: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> list[CatalogModel]:
    """The models of Google AI Studio."""
    pages = await fetch_paged_listing(
        _Models,
        _URL,
        headers={"x-goog-api-key": api_key},
        params={"pageSize": "1000"},
        next_page=lambda page: {"pageToken": page.next_page_token} if page.next_page_token else None,
        transport=transport,
    )
    return sorted((_catalog_model(model) for page in pages for model in page.models), key=lambda model: model.name)

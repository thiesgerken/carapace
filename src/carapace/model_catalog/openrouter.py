from __future__ import annotations

from decimal import Decimal

import httpx
from pydantic import BaseModel

from .http import fetch_listing
from .record import CatalogModel, ModelKind, TokenPrice


class _Architecture(BaseModel):
    input_modalities: list[str]
    output_modalities: list[str]


class _Reasoning(BaseModel):
    mandatory: bool | None = None
    supported_efforts: list[str] | None = None


class _Pricing(BaseModel):
    prompt: Decimal
    completion: Decimal
    request: Decimal = Decimal(0)


class _Model(BaseModel):
    id: str
    context_length: int | None = None
    architecture: _Architecture
    supported_parameters: list[str]
    endpoints: list[str] | None = None
    reasoning: _Reasoning | None = None
    pricing: _Pricing | None = None


class _Models(BaseModel):
    data: list[_Model]


def _may_chat(model: _Model) -> bool:
    # Batch variants have text output too, but take no chat requests.
    if model.endpoints is not None:
        return any(endpoint.endswith("/chat/completions") for endpoint in model.endpoints)
    return "text" in model.architecture.output_modalities


def _price(pricing: _Pricing | None) -> TokenPrice | None:
    # A router that bills the prices of the models it picks has -1.
    if pricing is None or pricing.prompt < 0 or pricing.completion < 0:
        return None
    # Billed only per request, so its tokens cost nothing, but it isn't free.
    if pricing.request and not (pricing.prompt or pricing.completion):
        return None
    return TokenPrice.from_single_token(pricing.prompt, pricing.completion)


def _catalog_model(model: _Model) -> CatalogModel:
    reasoning = model.reasoning or _Reasoning()
    # An empty list says nothing about the model.
    parameters = model.supported_parameters or None
    # Listed from the highest to the lowest.
    efforts = tuple(effort for effort in reversed(reasoning.supported_efforts or []) if effort != "none")
    return CatalogModel(
        name=model.id,
        kind=ModelKind.chat if _may_chat(model) else ModelKind.other,
        context_window=model.context_length or None,
        vision="image" in model.architecture.input_modalities,
        tools="tools" in parameters if parameters else None,
        thinking=True if model.reasoning is not None else "reasoning" in parameters if parameters else None,
        thinking_optional=not reasoning.mandatory if reasoning.mandatory is not None else None,
        thinking_efforts=efforts or None,
        price=_price(model.pricing),
    )


async def fetch_openrouter_catalog(
    base_url: str, api_key: str | None, *, transport: httpx.AsyncBaseTransport | None = None
) -> list[CatalogModel]:
    # What this key may use. The public list at /models answers without a key, so a wrong one would go unnoticed.
    listing = await fetch_listing(
        _Models,
        f"{base_url.rstrip('/')}/models/user",
        headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
        transport=transport,
    )
    return sorted((_catalog_model(model) for model in listing.data), key=lambda model: model.name)

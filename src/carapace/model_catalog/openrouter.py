from __future__ import annotations

import httpx
from pydantic import BaseModel

from .http import fetch_listing
from .record import CatalogModel, ModelKind

_KINDS = {
    "embeddings": ModelKind.embedding,
    "image": ModelKind.image,
    "audio": ModelKind.audio,
    "speech": ModelKind.audio,
    "transcription": ModelKind.audio,
    "video": ModelKind.video,
    "rerank": ModelKind.rerank,
}


class _Architecture(BaseModel):
    input_modalities: list[str]
    output_modalities: list[str]


class _Reasoning(BaseModel):
    mandatory: bool | None = None
    supported_efforts: list[str] | None = None


class _Model(BaseModel):
    id: str
    context_length: int | None = None
    architecture: _Architecture
    supported_parameters: list[str]
    reasoning: _Reasoning | None = None


class _Models(BaseModel):
    data: list[_Model]


def _kind(outputs: list[str]) -> ModelKind:
    if "text" in outputs:
        return ModelKind.chat
    return next((_KINDS[output] for output in outputs if output in _KINDS), ModelKind.other)


def _catalog_model(model: _Model) -> CatalogModel:
    reasoning = model.reasoning or _Reasoning()
    # Listed from the highest to the lowest.
    efforts = tuple(effort for effort in reversed(reasoning.supported_efforts or []) if effort != "none")
    return CatalogModel(
        name=model.id,
        kind=_kind(model.architecture.output_modalities),
        context_window=model.context_length or None,
        vision="image" in model.architecture.input_modalities,
        tools="tools" in model.supported_parameters,
        thinking=model.reasoning is not None or "reasoning" in model.supported_parameters,
        thinking_optional=not reasoning.mandatory if reasoning.mandatory is not None else None,
        thinking_efforts=efforts or None,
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

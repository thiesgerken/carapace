from __future__ import annotations

from decimal import Decimal

import httpx
from pydantic import BaseModel, Field

from .http import fetch_listing
from .record import CatalogModel, ModelKind, TokenPrice

_KINDS = {
    "chat": ModelKind.chat,
    # The proxy also serves these over chat completions.
    "responses": ModelKind.chat,
    "embedding": ModelKind.embedding,
    "image_generation": ModelKind.image,
    "image_edit": ModelKind.image,
    "audio_transcription": ModelKind.audio,
    "audio_speech": ModelKind.audio,
    "video_generation": ModelKind.video,
    "rerank": ModelKind.rerank,
}


class _ModelGroup(BaseModel):
    model_group: str
    mode: str | None = None
    max_input_tokens: float | None = Field(default=None, allow_inf_nan=False)
    supports_vision: bool | None = None
    supports_function_calling: bool | None = None
    supports_reasoning: bool | None = None
    supported_reasoning_efforts: tuple[str, ...] | None = None
    input_cost_per_token: Decimal | None = None
    output_cost_per_token: Decimal | None = None


class _ModelGroups(BaseModel):
    data: list[_ModelGroup]


def _catalog_model(group: _ModelGroup) -> CatalogModel:
    def flag(value: bool | None) -> bool | None:
        # For a model it has no metadata for, LiteLLM reports every flag as false, no context window, and a mode that is
        # null or "chat".
        has_metadata = group.mode is not None and group.max_input_tokens is not None
        return value if value or has_metadata else None

    input_price, output_price = group.input_cost_per_token, group.output_cost_per_token
    # LiteLLM fills in 0 for a price it doesn't know, also for models it has metadata for. A free model looks the same.
    has_price = input_price is not None and (input_price or output_price)

    # An empty list adds nothing to the reasoning flag, and a model with levels thinks, whatever the flag says.
    efforts = group.supported_reasoning_efforts or None
    return CatalogModel(
        name=group.model_group,
        kind=None if group.mode is None else _KINDS.get(group.mode, ModelKind.other),
        context_window=int(group.max_input_tokens) if group.max_input_tokens else None,
        vision=flag(group.supports_vision),
        tools=flag(group.supports_function_calling),
        thinking=True if efforts else flag(group.supports_reasoning),
        thinking_optional="none" in efforts if efforts else None,
        thinking_efforts=tuple(effort for effort in efforts if effort != "none") if efforts else None,
        price=TokenPrice.from_single_token(input_price, output_price) if has_price else None,
    )


async def fetch_litellm_catalog(
    base_url: str, api_key: str | None, *, transport: httpx.AsyncBaseTransport | None = None
) -> list[CatalogModel]:
    """The models a LiteLLM proxy lets *api_key* call, sorted by name."""
    # Connections usually point at the OpenAI-compatible API below /v1, the proxy's own routes are next to it.
    root = base_url.rstrip("/").removesuffix("/v1")
    groups = await fetch_listing(
        _ModelGroups,
        f"{root}/model_group/info",
        headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
        transport=transport,
    )
    return sorted((_catalog_model(group) for group in groups.data), key=lambda model: model.name)

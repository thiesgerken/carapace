from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel

from .http import fetch_listing
from .record import CatalogError, CatalogModel, CatalogUnavailableError, ModelKind


class _Architecture(BaseModel):
    input_modalities: list[str]
    output_modalities: list[str]


class _Meta(BaseModel):
    # What the server allows per request, unlike n_ctx_train, the window the model was trained with.
    n_ctx: int | None = None


class _Model(BaseModel):
    """An entry of ``GET /v1/models``. OpenAI reports only the ID, the other fields are llama.cpp's and vLLM's."""

    id: str
    architecture: _Architecture | None = None
    meta: _Meta | None = None
    # Only from llama.cpp's router. Some versions report the window the model was trained with here.
    context_length: int | None = None
    # Only from vLLM.
    max_model_len: int | None = None
    # From llama.cpp's router. Other servers may use the name for anything, which must not fail the listing.
    status: Any = None

    @property
    def not_loaded(self) -> bool:
        """Whether llama.cpp says that it hasn't loaded the model, and so may not know everything about it yet."""
        match self.status:
            case {"value": str(state)}:
                return state != "loaded"
        # Without the router, older versions send ``"meta": null`` while they load their model.
        return self.meta is None and "meta" in self.model_fields_set

    @property
    def context_window(self) -> int | None:
        return (self.meta.n_ctx if self.meta else None) or self.context_length or self.max_model_len or None

    @property
    def described(self) -> bool:
        return any(field is not None for field in (self.architecture, self.meta, self.context_window))


class _Models(BaseModel):
    data: list[_Model]


class _LmStudioReasoning(BaseModel):
    allowed_options: list[str]


class _LmStudioCapabilities(BaseModel):
    vision: bool | None = None
    trained_for_tool_use: bool | None = None
    reasoning: _LmStudioReasoning | None = None


class _LmStudioConfig(BaseModel):
    context_length: int


class _LmStudioInstance(BaseModel):
    id: str
    config: _LmStudioConfig


class _LmStudioModel(BaseModel):
    type: str
    key: str
    loaded_instances: list[_LmStudioInstance]
    max_context_length: int | None = None
    capabilities: _LmStudioCapabilities = _LmStudioCapabilities()


class _LmStudioModels(BaseModel):
    models: list[_LmStudioModel]


@dataclass(frozen=True)
class OpenAICompatibleCatalog:
    models: list[CatalogModel]
    # The names of models that the server hasn't loaded. What it doesn't say about them isn't necessarily unknown.
    not_loaded: frozenset[str]


def _authorization(api_key: str | None) -> Mapping[str, str]:
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def _llama_kind(architecture: _Architecture | None) -> ModelKind | None:
    # llama.cpp also says "text" when it knows nothing, so that proves no chat model.
    if architecture is None or "text" in architecture.output_modalities:
        return None
    return ModelKind.audio if "audio" in architecture.output_modalities else ModelKind.other


def _llama_vision(model: _Model) -> bool | None:
    if model.architecture is None:
        return None
    if "image" in model.architecture.input_modalities:
        return True
    # Before a model is loaded, "text" alone is also what the server says when it can't read the model file.
    return False if model.meta is not None else None


def _catalog_model(model: _Model) -> CatalogModel:
    return CatalogModel(
        name=model.id,
        kind=_llama_kind(model.architecture),
        context_window=model.context_window,
        vision=_llama_vision(model),
    )


def _lm_studio_catalog_model(name: str, model: _LmStudioModel) -> CatalogModel:
    # A loaded instance can have a smaller window than the model supports, and requests go to that instance.
    instances = sorted(model.loaded_instances, key=lambda instance: instance.id != name)
    options = model.capabilities.reasoning.allowed_options if model.capabilities.reasoning else None
    levels = tuple(option for option in options or [] if option not in ("on", "off"))
    return CatalogModel(
        name=name,
        kind={"llm": ModelKind.chat, "embedding": ModelKind.embedding}.get(model.type, ModelKind.other),
        context_window=(instances[0].config.context_length if instances else model.max_context_length) or None,
        vision=model.capabilities.vision,
        tools=model.capabilities.trained_for_tool_use,
        thinking=options != ["off"] if options else None,
        thinking_optional="off" in options if options else None,
        thinking_efforts=levels or None,
    )


async def _lm_studio_models(
    base_url: str, api_key: str | None, transport: httpx.AsyncBaseTransport | None
) -> dict[str, _LmStudioModel]:
    """LM Studio's own listing by every name a request can use, empty for any other server."""
    root = base_url.removesuffix("/v1")
    try:
        listing = await fetch_listing(
            _LmStudioModels, f"{root}/api/v1/models", headers=_authorization(api_key), transport=transport
        )
    except CatalogUnavailableError:
        # It can still be LM Studio, and a list without its metadata would erase what is known about the models.
        raise
    except CatalogError:
        return {}
    by_name = {model.key: model for model in listing.models}
    return by_name | {instance.id: model for model in listing.models for instance in model.loaded_instances}


async def fetch_openai_catalog(
    base_url: str, api_key: str | None, *, transport: httpx.AsyncBaseTransport | None = None
) -> list[CatalogModel]:
    listing = await fetch_listing(
        _Models, f"{base_url.rstrip('/')}/models", headers=_authorization(api_key), transport=transport
    )
    return sorted((CatalogModel(name=model.id) for model in listing.data), key=lambda model: model.name)


async def fetch_openai_compatible_catalog(
    base_url: str, api_key: str | None, *, transport: httpx.AsyncBaseTransport | None = None
) -> OpenAICompatibleCatalog:
    """The models of any server with OpenAI's API, with the metadata that llama.cpp and LM Studio add to it."""
    base_url = base_url.rstrip("/")
    listing = await fetch_listing(_Models, f"{base_url}/models", headers=_authorization(api_key), transport=transport)
    models = {model.id: _catalog_model(model) for model in listing.data}
    if not any(model.described for model in listing.data):
        described = await _lm_studio_models(base_url, api_key, transport)
        models |= {name: _lm_studio_catalog_model(name, described[name]) for name in models if name in described}
    return OpenAICompatibleCatalog(
        sorted(models.values(), key=lambda model: model.name),
        not_loaded=frozenset(model.id for model in listing.data if model.not_loaded),
    )

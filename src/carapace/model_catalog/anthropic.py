from __future__ import annotations

import httpx
from pydantic import BaseModel

from .http import fetch_paged_listing
from .record import CatalogModel, ModelKind


class _Support(BaseModel):
    supported: bool


class _Effort(_Support):
    low: _Support | None = None
    medium: _Support | None = None
    high: _Support | None = None
    xhigh: _Support | None = None
    max: _Support | None = None

    @property
    def levels(self) -> tuple[str, ...]:
        by_name = {"low": self.low, "medium": self.medium, "high": self.high, "xhigh": self.xhigh, "max": self.max}
        return tuple(name for name, level in by_name.items() if level is not None and level.supported)


class _ThinkingTypes(BaseModel):
    disabled: _Support | None = None


class _Thinking(_Support):
    types: _ThinkingTypes = _ThinkingTypes()


class _Capabilities(BaseModel):
    image_input: _Support | None = None
    thinking: _Thinking | None = None
    effort: _Effort | None = None


class _Model(BaseModel):
    id: str
    max_input_tokens: int | None = None
    capabilities: _Capabilities | None = None


class _Models(BaseModel):
    data: list[_Model]
    has_more: bool = False
    last_id: str | None = None


def _catalog_model(model: _Model) -> CatalogModel:
    capabilities = model.capabilities or _Capabilities()
    thinking = capabilities.thinking
    thinks = thinking is not None and thinking.supported
    disabled = thinking.types.disabled if thinking is not None and thinks else None
    return CatalogModel(
        name=model.id,
        # The Models API lists what the Messages API serves, nothing else.
        kind=ModelKind.chat,
        context_window=model.max_input_tokens or None,
        vision=capabilities.image_input.supported if capabilities.image_input else None,
        thinking=thinking.supported if thinking is not None else None,
        thinking_optional=disabled.supported if disabled is not None else None,
        # Models without effort support can think all the same, with a token budget.
        thinking_efforts=(capabilities.effort.levels or None) if thinks and capabilities.effort else None,
    )


async def fetch_anthropic_catalog(
    base_url: str, api_key: str | None, *, transport: httpx.AsyncBaseTransport | None = None
) -> list[CatalogModel]:
    pages = await fetch_paged_listing(
        _Models,
        f"{base_url.rstrip('/')}/v1/models",
        headers={"anthropic-version": "2023-06-01"} | ({"x-api-key": api_key} if api_key else {}),
        params={"limit": "1000"},
        next_page=lambda page: {"after_id": page.last_id} if page.has_more and page.last_id else None,
        transport=transport,
    )
    return sorted((_catalog_model(model) for page in pages for model in page.data), key=lambda model: model.name)

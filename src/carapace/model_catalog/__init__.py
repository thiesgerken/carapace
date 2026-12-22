"""What a provider's listing endpoint says about the models it offers, one adapter module per provider type."""

from .anthropic import fetch_anthropic_catalog
from .chatgpt import ChatGPTCatalog, fetch_chatgpt_catalog
from .google import fetch_google_catalog
from .litellm import fetch_litellm_catalog
from .openai import OpenAICompatibleCatalog, fetch_openai_catalog, fetch_openai_compatible_catalog
from .openrouter import fetch_openrouter_catalog
from .record import CatalogError, CatalogModel, ModelKind, TokenPrice

__all__ = [
    "CatalogError",
    "CatalogModel",
    "ChatGPTCatalog",
    "ModelKind",
    "OpenAICompatibleCatalog",
    "TokenPrice",
    "fetch_anthropic_catalog",
    "fetch_chatgpt_catalog",
    "fetch_google_catalog",
    "fetch_litellm_catalog",
    "fetch_openai_catalog",
    "fetch_openai_compatible_catalog",
    "fetch_openrouter_catalog",
]

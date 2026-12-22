"""What a provider's listing endpoint says about the models it offers, one adapter module per provider type."""

from .litellm import fetch_litellm_catalog
from .record import CatalogError, CatalogModel, ModelKind

__all__ = ["CatalogError", "CatalogModel", "ModelKind", "fetch_litellm_catalog"]

"""Catalog entries for tests that only care about a model ID."""

from __future__ import annotations

from carapace.models.config import AvailableModelEntry


def model_entry(model_id: str) -> AvailableModelEntry:
    """The entry whose default ID is *model_id*; an ID that names no provider gets the unpriced provider ``test``."""
    if ":" in model_id:
        return AvailableModelEntry.model_validate(model_id)
    return AvailableModelEntry(provider="test", name=model_id, id=model_id)

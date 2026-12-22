from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class CatalogError(Exception):
    """A catalog could not be read. The message is meant for the admin who set up the connection."""


class CatalogUnavailableError(CatalogError):
    """The server did not answer or had a problem of its own, which says nothing about what it offers."""


class ModelKind(StrEnum):
    chat = "chat"
    embedding = "embedding"
    image = "image"
    audio = "audio"
    video = "video"
    rerank = "rerank"
    # The provider names a kind, but none that carapace knows. It is not a chat model.
    other = "other"


class CatalogModel(BaseModel):
    """One model as its provider describes it.

    None always means that the provider does not say, never that the model lacks something: self-hosted models often
    come without any metadata.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # What requests call the model.
    name: str
    kind: ModelKind | None = None
    context_window: int | None = None
    vision: bool | None = None
    tools: bool | None = None
    thinking: bool | None = None
    # False for a model that always thinks.
    thinking_optional: bool | None = None
    # The provider's own names, which can include levels that carapace has no setting for. "Off" is not a level, see
    # thinking_optional.
    thinking_efforts: tuple[str, ...] | None = None

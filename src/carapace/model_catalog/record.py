from __future__ import annotations

from decimal import Decimal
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


class TokenPrice(BaseModel):
    """USD per 1M tokens, without the higher rates that some models have for long requests."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input: Decimal
    # None for a model that is only billed for its input, such as an embedding model.
    output: Decimal | None

    @classmethod
    def from_single_token(cls, input: Decimal, output: Decimal | None) -> TokenPrice:
        """From USD per token, the unit that providers report."""
        return cls(input=input * 1_000_000, output=None if output is None else output * 1_000_000)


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
    price: TokenPrice | None = None

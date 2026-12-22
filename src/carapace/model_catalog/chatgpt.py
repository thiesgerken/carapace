from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass

from loguru import logger
from pydantic import BaseModel
from pydantic_ai.providers.openai_codex import OpenAICodexProvider

from .record import CatalogError, CatalogModel, ModelKind

# The backend leaves out models that need a newer Codex CLI than the version it is told. A real version would hide new
# models as it ages, so this one is higher than any the CLI will have soon.
_CLIENT_VERSION = "99.0.0"
_TIMEOUT_SECONDS = 20.0

# Keeps queries from being garbage-collected while they run, also when nobody waits for them any more.
_running: set[asyncio.Task[list[CatalogModel]]] = set()


class _ReasoningLevel(BaseModel):
    effort: str


class _Model(BaseModel):
    """An entry of the list that the Codex CLI reads. It is not a documented API."""

    slug: str
    visibility: str
    context_window: int | None = None
    input_modalities: list[str] | None = None
    supported_reasoning_levels: list[_ReasoningLevel] | None = None


class _Models(BaseModel):
    models: list[_Model]


@dataclass(frozen=True, slots=True)
class ChatGPTCatalog:
    models: list[CatalogModel]
    # Users whose list is missing. Models that only their plans offer can be absent, so absence proves nothing then.
    failed_users: tuple[str, ...]


def _catalog_model(model: _Model) -> CatalogModel:
    levels = [level.effort for level in model.supported_reasoning_levels or []]
    efforts = tuple(level for level in levels if level != "none")
    return CatalogModel(
        name=model.slug,
        kind=ModelKind.chat,
        context_window=model.context_window or None,
        vision=None if model.input_modalities is None else "image" in model.input_modalities,
        thinking=bool(efforts) if levels else None,
        thinking_optional="none" in levels if efforts else None,
        thinking_efforts=efforts or None,
    )


async def _fetch_for_login(provider: OpenAICodexProvider) -> list[CatalogModel]:
    client = provider.client.with_options(max_retries=0, timeout=_TIMEOUT_SECONDS)
    listing = await client.get("/models", cast_to=object, options={"params": {"client_version": _CLIENT_VERSION}})
    return [_catalog_model(model) for model in _Models.model_validate(listing).models if model.visibility == "list"]


async def _fetch_for_user(user: str, provider: OpenAICodexProvider) -> list[CatalogModel] | None:
    """None when the user's login or the request fails: the other users' lists still count."""
    query = asyncio.create_task(_fetch_for_login(provider))
    _running.add(query)
    query.add_done_callback(_finish)
    # Never cancelled: a token refresh that is cut off has already spent its single-use refresh token, and losing the
    # new one would log the user out.
    done, _ = await asyncio.wait([query], timeout=_TIMEOUT_SECONDS)
    if not done:
        logger.warning(f"The ChatGPT model list for user {user!r} did not arrive in {_TIMEOUT_SECONDS:.0f} seconds")
        return None
    try:
        return query.result()
    except Exception as exc:
        # Everything: an error that got out would fail the list for all users, and its traceback holds the tokens. For
        # the same reason, only the type is logged: the message can carry details of the account or the login.
        logger.warning(f"The ChatGPT model list for user {user!r} could not be read: {type(exc).__name__}")
        return None


def _finish(query: asyncio.Task[list[CatalogModel]]) -> None:
    _running.discard(query)
    # Marks a failure as seen. If nobody waits for the query any more, asyncio would log it with its message.
    if not query.cancelled():
        query.exception()


async def fetch_chatgpt_catalog(providers: Mapping[str, OpenAICodexProvider]) -> ChatGPTCatalog:
    """The union of what the Codex backend lists for each user in *providers*, since it depends on their plan.

    *providers* have to be the ones that serve the users' requests (``CodexAccounts.provider_for``): a second one could
    spend the same single-use refresh token and log the user out.
    """
    if not providers:
        raise CatalogError(
            "No user has connected a ChatGPT subscription yet. Connect yours under Settings > Account first."
        )
    users = sorted(providers)
    listings = await asyncio.gather(*(_fetch_for_user(user, providers[user]) for user in users))
    failed = tuple(user for user, listing in zip(users, listings, strict=True) if listing is None)
    if len(failed) == len(users):
        raise CatalogError("The model list could not be read with the ChatGPT login of any connected user")
    models: dict[str, CatalogModel] = {}
    for listing in listings:
        for model in listing or []:
            models.setdefault(model.name, model)
    return ChatGPTCatalog(models=[models[name] for name in sorted(models)], failed_users=failed)

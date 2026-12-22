"""Pydantic AI model construction: retry-capable HTTP and config-backed model factory."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast

from httpx2 import AsyncClient, HTTPStatusError, Timeout
from pydantic import SecretStr
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ModelHTTPError, UserError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestContext, ModelRequestParameters, StreamedResponse, infer_model
from pydantic_ai.models.anthropic import AnthropicCompaction
from pydantic_ai.models.openai import OpenAICompaction
from pydantic_ai.models.openai_codex import OpenAICodexModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.profiles.anthropic import ANTHROPIC_THINKING_BUDGET_MAP
from pydantic_ai.providers import Provider, infer_provider, infer_provider_class
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openai_codex import OpenAICodexProvider
from pydantic_ai.retries import AsyncHTTPX2TenacityTransport, RetryConfig, wait_retry_after
from pydantic_ai.settings import ModelSettings
from tenacity import retry_if_exception_type, stop_after_attempt, wait_exponential

from .models.config import (
    CODEX_PROVIDER,
    SELF_HOSTED_CONNECTION_TYPES,
    AvailableModelEntry,
    Config,
    ConnectionType,
    agent_available_model_entries,
)

ThinkingSetting = bool | Literal["minimal", "low", "medium", "high", "xhigh"]

# Output headroom reserved above a budget-based thinking allowance. Anthropic rejects
# requests where max_tokens <= thinking.budget_tokens, and pydantic_ai defaults max_tokens
# to 4096 — too small once thinking maps to a budget (e.g. True -> 10000).
_THINKING_OUTPUT_RESERVE = 8192

# Stand-in for an absent provider key: keeps model construction working so the failure
# surfaces as a provider auth error on the first request instead of blocking server startup.
_PLACEHOLDER_API_KEY = "carapace-unconfigured-api-key"


def retry_http_client() -> AsyncClient:
    transport = AsyncHTTPX2TenacityTransport(
        config=RetryConfig(
            retry=retry_if_exception_type((HTTPStatusError, ConnectionError)),
            wait=wait_retry_after(fallback_strategy=wait_exponential(multiplier=1, max=60), max_wait=300),
            stop=stop_after_attempt(5),
            reraise=True,
        ),
        validate_response=lambda r: r.raise_for_status() if r.status_code in (429, 502, 503, 504) else None,
    )
    return AsyncClient(transport=transport, timeout=Timeout(connect=15.0, read=300.0, write=15.0, pool=60.0))


# pydantic-ai v2 renamed the Google provider prefixes; keep pre-v2 configs working.
_PROVIDER_ALIASES = {"google-gla": "google", "google-vertex": "google-cloud"}


def normalize_provider_prefix(model_name: str) -> str:
    """Rewrite legacy ``provider:name`` prefixes (e.g. ``google-gla``) to their v2 names."""
    prefix, sep, rest = model_name.partition(":")
    if sep and prefix in _PROVIDER_ALIASES:
        return f"{_PROVIDER_ALIASES[prefix]}:{rest}"
    return model_name


def infer_model_with_retry_transport(
    model_name: str, *, base_url: str | None = None, api_key: SecretStr | None = None
) -> Model:
    """Create a Pydantic AI model with retry-capable HTTP transport.

    Without *base_url*, the provider uses its own endpoint, and without *api_key* also the credentials from the
    environment. Those never go to a *base_url*: they belong to the provider, not to whatever host it names.
    """
    model_name = normalize_provider_prefix(model_name)
    http_client = retry_http_client()

    def _provider_factory(name: str) -> Provider:
        if name.startswith("gateway/"):
            return infer_provider(name)
        cls = infer_provider_class(name)
        params = inspect.signature(cls).parameters
        kwargs: dict[str, object] = {"http_client": http_client} if "http_client" in params else {}
        if base_url is not None:
            kwargs["base_url"] = base_url
            kwargs["api_key"] = _PLACEHOLDER_API_KEY
        if api_key is not None:
            # A plain string: not every provider takes a SecretStr.
            kwargs["api_key"] = api_key.get_secret_value()
        try:
            return cls(**kwargs)  # type: ignore[arg-type]
        except UserError:
            # Providers reject construction when no key is in the environment. A keyless
            # endpoint (self-hosted proxy behind ANTHROPIC_BASE_URL) is legitimate, and an
            # admin must be able to boot the server before configuring credentials, so hand
            # over a placeholder and let the provider answer with 401 if it does want a key.
            if "api_key" not in params or api_key is not None:
                raise
            return cls(api_key=_PLACEHOLDER_API_KEY, **kwargs)  # type: ignore[arg-type]

    return infer_model(model_name, provider_factory=_provider_factory)


class SlotLimitedModel(WrapperModel):
    """Holds one of the server's LLM slots (``agent.max_parallel_llm``) for each model request.

    Only the request itself takes a slot: tool runs, sentinel reviews and waits for the user
    between requests hold none, so a turn parked on an approval never blocks other sessions.
    """

    def __init__(self, wrapped: Model, slots: asyncio.Semaphore) -> None:
        super().__init__(wrapped)
        self._slots = slots

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        async with self._slots:
            return await super().request(messages, model_settings, model_request_parameters)

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        async with (
            self._slots,
            super().request_stream(messages, model_settings, model_request_parameters, run_context) as response,
        ):
            yield response


class DisabledModelError(ValueError):
    """Raised when a model exists in the catalog but is switched off."""


def resolve_available_model_entry(config: Config, model_name: str) -> AvailableModelEntry:
    entries = {e.model_id: e for e in agent_available_model_entries(config.agent)}
    entry = entries.get(model_name)
    if entry is None:
        raise ValueError(f"Model {model_name!r} is not registered in agent.available_models")
    if not entry.enabled:
        raise DisabledModelError(f"Model {model_name!r} is disabled")
    return entry


def model_supports_vision(config: Config, model_name: str) -> bool:
    """Whether the registered model accepts image input. Unknown ids are treated as text-only."""
    try:
        return resolve_available_model_entry(config, model_name).accepts_images
    except ValueError:
        return False


# LiteLLM, vLLM and llama.cpp all turn thinking off for "none".
_REASONING_EFFORTS = {True: "medium", False: "none"}


def _loses_its_thinking_setting(entry: AvailableModelEntry) -> bool:
    """Whether pydantic-ai would wrongly drop the setting: on OpenAI's APIs, it only passes it on for the names of
    OpenAI's own reasoning models. That is right for OpenAI itself, but a proxy's names look different, even
    ``openai/gpt-5.5``."""
    is_self_hosted = entry.connection.type in SELF_HOSTED_CONNECTION_TYPES
    return is_self_hosted and not (OpenAIProvider.model_profile(entry.name) or {}).get("supports_thinking", False)


def model_settings_for_entry(
    entry: AvailableModelEntry,
    *,
    default_thinking: ThinkingSetting | None = None,
) -> ModelSettings | None:
    settings: dict[str, object] = {}
    if entry.provider == "openrouter":
        settings["openrouter_usage"] = {"include": True}
    thinking = entry.thinking if entry.thinking is not None else default_thinking
    if _loses_its_thinking_setting(entry):
        # Not the default: an older Claude model behind a proxy would think, and then reject forced tool calls and tool
        # results without its thinking blocks, which this API has no field for. A server can also reject the parameter.
        if entry.thinking is not None:
            settings["openai_reasoning_effort"] = (
                _REASONING_EFFORTS[entry.thinking] if isinstance(entry.thinking, bool) else entry.thinking
            )
    elif thinking is not None:
        settings["thinking"] = thinking
        # Anthropic-specific: their API counts thinking tokens toward max_tokens and rejects
        # requests where max_tokens <= thinking.budget_tokens. pydantic_ai translates a unified
        # thinking level into an Anthropic budget only for budget-based models (those without
        # adaptive thinking, e.g. haiku-4-5), so we must raise max_tokens above that budget.
        # Other providers have no budget to exceed; OpenAI still counts reasoning towards max_tokens.
        budget = ANTHROPIC_THINKING_BUDGET_MAP.get(thinking)
        if entry.provider == "anthropic" and budget is not None and "max_tokens" not in settings:
            settings["max_tokens"] = budget + _THINKING_OUTPUT_RESERVE
    if entry.thinking_budget_tokens is not None:
        settings["extra_body"] = {"thinking_budget_tokens": entry.thinking_budget_tokens}
    return cast(ModelSettings, settings) if settings else None


def model_settings_for_config(
    config: Config,
    model_name: str,
    *,
    default_thinking: ThinkingSetting | None = None,
) -> ModelSettings | None:
    entry = resolve_available_model_entry(config, model_name)
    return model_settings_for_entry(entry, default_thinking=default_thinking)


def with_prompt_cache(settings: ModelSettings | None, *, conversation: bool) -> ModelSettings:
    """*settings* plus prompt caching, for a role whose prompt prefix repeats between its calls.

    Breakpoints go after the tool definitions and the static instructions, and with
    *conversation* also on the growing message history. One-off calls never reread their user
    prompt, so they cache the prefix only. Only Anthropic (direct or on Bedrock) needs explicit
    breakpoints. pydantic-ai's unified `cache` setting would also send OpenAI's
    `prompt_cache_options`, which models like the Codex backend reject, so this sets the
    provider-specific keys, which every other provider ignores.
    """
    cache = {
        "anthropic_cache_instructions": True,
        "anthropic_cache_tool_definitions": True,
        "anthropic_cache": conversation,
        "bedrock_cache_instructions": True,
        "bedrock_cache_tool_definitions": True,
        "bedrock_cache_messages": conversation,
    }
    return cast(ModelSettings, {**(settings or {}), **cache})


# Anthropic rejects a compaction trigger below this many input tokens.
ANTHROPIC_MIN_COMPACTION_TOKENS = 50_000


# The provider decides by its own token count when to compact, and it is not the count it reports back: a request
# just over the threshold without a compaction is the edge of that difference, not a refusal. Only one more than
# this share over the threshold counts as skipped.
PROVIDER_COMPACTION_TOLERANCE = 0.10


@dataclass(frozen=True, slots=True)
class ProviderCompaction:
    """Server-side compaction for one model: the capability that turns it on and the provider name it
    stamps on its ``CompactionPart``s (which only that provider reads back)."""

    capability: AbstractCapability[Any]
    provider_name: str
    # The input size at which the provider was asked to compact (Anthropic's is clamped to its minimum).
    threshold: int
    # A request of more input tokens without a compaction means the provider skipped it (see skip_limit).
    skipped_above: int


def skip_limit(threshold: int, window: int) -> int:
    """*threshold* plus the tolerance, but at most halfway from the threshold to the context window *window*: a
    configured threshold close to the window still leaves room to catch a skip before the window fills."""
    return threshold + max(0, min(int(threshold * PROVIDER_COMPACTION_TOLERANCE), (window - threshold) // 2))


def provider_compaction(entry: AvailableModelEntry, *, instructions: str) -> ProviderCompaction | None:
    """Server-side compaction for *entry*, at its compaction threshold, or None where carapace compacts locally.

    *instructions* replace the provider's own summarization prompt where it takes one (Anthropic).
    OpenAI's Responses API takes none. A self-hosted connection may be any server that speaks the Responses
    API, so only OpenAI itself counts. The Codex backend honours ``context_management`` too, though the
    Codex CLI never uses it (verified live in #485).
    """
    match entry.provider:
        case "anthropic":
            threshold = max(entry.compaction_threshold, ANTHROPIC_MIN_COMPACTION_TOKENS)
            capability: AbstractCapability[Any] = AnthropicCompaction(
                token_threshold=threshold, instructions=instructions
            )
            name = "anthropic"
        case "openai-responses" if entry.connection.type is ConnectionType.openai:
            threshold = entry.compaction_threshold
            capability, name = OpenAICompaction(token_threshold=threshold), "openai"
        case "openai-codex":
            threshold = entry.compaction_threshold
            capability, name = OpenAICompaction(token_threshold=threshold), CODEX_PROVIDER
        case _:
            return None
    return ProviderCompaction(capability, name, threshold, skip_limit(threshold, entry.context_window))


def rejects_provider_compaction(error: Exception) -> bool:
    """Whether *error* is the provider refusing the server-side compaction setting itself."""
    return isinstance(error, ModelHTTPError) and error.status_code == 400 and "context_management" in str(error.body)


@dataclass
class ProviderCompactionRejectionCapability(AbstractCapability[Any]):
    """Reports a provider that rejects server-side compaction, then lets the request fail as it would.

    *on_rejected* takes the provider's error message. It is meant to switch the model to carapace's own
    compaction, so the failed request is the only one: a retry inside the run is not possible, since a
    capability may send a request only once.
    """

    on_rejected: Callable[[str], None]

    async def on_model_request_error(
        self, ctx: RunContext[Any], *, request_context: ModelRequestContext, error: Exception
    ) -> ModelResponse:
        if rejects_provider_compaction(error):
            self.on_rejected(str(error))
        raise error


class ModelFactory(Protocol):
    """Builds a registered model for the user whose request it will serve.

    The user matters for providers that authenticate per user (ChatGPT subscriptions), so a model
    built for one user must never serve another user's requests.
    """

    def __call__(self, model_name: str, *, user: str) -> Model: ...


def make_model_factory(
    config: Config,
    codex_provider_for: Callable[[str], OpenAICodexProvider],
) -> ModelFactory:
    """Build registered models with the endpoint and credential of their connection."""

    def factory(model_name: str, *, user: str) -> Model:
        entry = resolve_available_model_entry(config, model_name)
        connection = entry.connection
        if connection.type is ConnectionType.chatgpt:
            return OpenAICodexModel(entry.name, provider=codex_provider_for(user))
        return infer_model_with_retry_transport(
            f"{connection.provider}:{entry.name}",
            base_url=connection.base_url,
            api_key=connection.api_key.resolve() if connection.api_key is not None else None,
        )

    return factory

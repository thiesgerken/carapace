from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Any, Literal, Protocol, TypedDict, assert_never

import tiktoken
from genai_prices import Usage as PriceUsage
from genai_prices import calc_price
from genai_prices.types import PriceCalculation, TieredPrices
from loguru import logger
from pydantic import BaseModel, Field, PrivateAttr
from pydantic_ai import AgentRunResult
from pydantic_ai.capabilities.abstract import AbstractCapability, WrapModelRequestHandler
from pydantic_ai.messages import (
    MULTI_MODAL_CONTENT_TYPES,
    AgentStreamEvent,
    CompactionPart,
    FilePart,
    InstructionPart,
    ModelMessage,
    ModelRequest,
    ModelRequestPart,
    ModelResponse,
    ModelResponsePart,
    NativeToolCallPart,
    NativeToolReturnPart,
    PartDeltaEvent,
    PartStartEvent,
    RetryFeedbackPart,
    SpeechPart,
    SystemPromptPart,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    ToolCallPart,
    ToolCallPartDelta,
    ToolReturnPart,
    UserPromptPart,
    post_compaction_window,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import AgentDepsT, RunContext, ToolDefinition
from pydantic_ai.usage import RequestUsage, RunUsage, UsageLimits

from .model_catalog import TokenPrice
from .models.config import OPENAI_COMPATIBLE_PROVIDERS, AvailableModelEntry, ModelOrigin
from .models.session import SessionBudget
from .spans import current_span_ref


class ModelUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    input_audio_tokens: int = 0
    output_audio_tokens: int = 0
    cache_audio_read_tokens: int = 0
    requests: int = 0
    # Only what providers charged, for those that send it with the response (OpenRouter, for example).
    cost_usd: Decimal = Decimal(0)
    # The whole cost, subscription usage included, at the prices that applied when it was recorded. None on usage
    # from before it was stored, and in totals across several models, which don't keep it.
    equivalent_cost_usd: Decimal | None = None


# genai-prices' name for the LiteLLM proxy: it takes the provider from a ``gemini/`` style prefix of the model
# name, and without one looks for the provider that offers a model of that name.
_LITELLM_PRICING = "litellm"


def _calculate_price(origin: ModelOrigin, usage: PriceUsage) -> PriceCalculation | None:
    """None when the model has no known pricing."""
    providers = [origin.provider]
    if origin.provider in OPENAI_COMPATIBLE_PROVIDERS:
        # Such an endpoint may be a proxy that offers other vendors' models.
        providers.append(_LITELLM_PRICING)
    for provider_id in providers:
        try:
            return calc_price(usage, model_ref=origin.name, provider_id=provider_id)
        except LookupError:
            continue
    return None


def _base_price(price: Decimal | TieredPrices | None) -> Decimal | None:
    return price.base if isinstance(price, TieredPrices) else price


def list_token_price(origin: ModelOrigin) -> TokenPrice | None:
    """None when the model has no known pricing, or none per token."""
    calculation = _calculate_price(origin, PriceUsage())
    if calculation is None or (input_price := _base_price(calculation.model_price.input_mtok)) is None:
        return None
    return TokenPrice(input=input_price, output=_base_price(calculation.model_price.output_mtok))


def _list_calculation(origin: ModelOrigin, u: ModelUsage | RunUsage | RequestUsage) -> PriceCalculation | None:
    """None when the model has no known pricing."""
    usage = PriceUsage(
        input_tokens=u.input_tokens,
        output_tokens=u.output_tokens,
        cache_read_tokens=u.cache_read_tokens,
        cache_write_tokens=u.cache_write_tokens,
        input_audio_tokens=u.input_audio_tokens,
        output_audio_tokens=u.output_audio_tokens,
        cache_audio_read_tokens=u.cache_audio_read_tokens,
    )
    calculation = _calculate_price(origin, usage)
    if calculation is None:
        logger.debug(f"No pricing data for {origin}")
    return calculation


def _at_reported_price(cost: Decimal, listed: Decimal | None, reported: Decimal | None, tokens: int) -> Decimal:
    """*cost* of *tokens* at list price, moved from the *listed* to the *reported* price per 1M tokens.

    That keeps the discounts for cached tokens and the higher rates for long requests, which providers don't report.
    Without a list price every token costs the same, so a budget is reached too early rather than too late.
    """
    if reported is None:
        return cost
    if not listed:
        return tokens * reported / 1_000_000
    return cost * reported / listed


def price_for_usage(model: AvailableModelEntry, usage: RunUsage | RequestUsage) -> Decimal | None:
    """The price of *usage*, a single request: what the provider reports for the model comes before the list price.

    None when neither is known. Ignores whether a subscription covers it, see ``cost_split``.
    """
    listed = _list_calculation(model.origin, usage)
    reported = model.catalog.price if model.catalog is not None else None
    if reported is None:
        return None if listed is None else listed.total_price
    if listed is None:
        return (usage.input_tokens * reported.input + usage.output_tokens * (reported.output or 0)) / 1_000_000
    prices = listed.model_price
    # Fees that are neither input nor output, such as one per request, stay as listed.
    fees = listed.total_price - listed.input_price - listed.output_price
    return (
        fees
        + _at_reported_price(listed.input_price, _base_price(prices.input_mtok), reported.input, usage.input_tokens)
        + _at_reported_price(listed.output_price, _base_price(prices.output_mtok), reported.output, usage.output_tokens)
    )


def _price_of_old_usage(origin: ModelOrigin, u: ModelUsage) -> Decimal:
    """The cost of usage from before costs were stored: the higher of list price and provider-reported cost."""
    listed = _list_calculation(origin, u)
    return max(u.cost_usd, Decimal(0) if listed is None else listed.total_price)


@dataclass(frozen=True)
class CostSplit:
    """USD cost of some usage, split by what is actually billed."""

    # Billed per token: what the provider charged, or the price. Subscription usage adds nothing.
    actual: Decimal = Decimal(0)
    # The price of everything, subscription usage included: what it would have cost on the API.
    equivalent: Decimal = Decimal(0)

    def __add__(self, other: CostSplit) -> CostSplit:
        return CostSplit(actual=self.actual + other.actual, equivalent=self.equivalent + other.equivalent)


def cost_split(origin: ModelOrigin, equivalent: Decimal) -> CostSplit:
    """Split a price: a subscription model bills nothing per token, any other model the whole price."""
    return CostSplit(actual=Decimal(0) if origin.is_subscription else equivalent, equivalent=equivalent)


def usage_cost(origin: ModelOrigin, usage: ModelUsage) -> CostSplit:
    stored = usage.equivalent_cost_usd
    return cost_split(origin, _price_of_old_usage(origin, usage) if stored is None else stored)


def _merge_run_usage_into_bucket(bucket: ModelUsage, usage: RunUsage | RequestUsage) -> None:
    bucket.input_tokens += usage.input_tokens or 0
    bucket.output_tokens += usage.output_tokens or 0
    bucket.cache_read_tokens += usage.cache_read_tokens or 0
    bucket.cache_write_tokens += usage.cache_write_tokens or 0
    bucket.input_audio_tokens += usage.input_audio_tokens or 0
    bucket.output_audio_tokens += usage.output_audio_tokens or 0
    bucket.cache_audio_read_tokens += usage.cache_audio_read_tokens or 0
    bucket.requests += usage.requests


def _merge_cost_into_bucket(bucket: ModelUsage, cost_usd: Decimal | None) -> None:
    if cost_usd is not None:
        bucket.cost_usd += cost_usd


def _coerce_cost_usd(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int | float | str):
        try:
            return Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
    return None


def _charged_cost(provider_details: dict[str, Any]) -> Decimal | None:
    cost = _coerce_cost_usd(provider_details.get("cost"))
    if not provider_details.get("is_byok"):
        return cost
    # With the user's own provider key on OpenRouter, the provider bills the request and "cost" is only OpenRouter's
    # fee, which is missing if it is 0.
    upstream = _coerce_cost_usd(provider_details.get("upstream_inference_cost"))
    return cost if upstream is None else upstream + (cost or 0)


def provider_cost_usd_from_messages(messages: list[ModelMessage]) -> Decimal | None:
    total = Decimal(0)
    found = False
    for message in messages:
        if not isinstance(message, ModelResponse) or message.provider_details is None:
            continue
        cost = _charged_cost(message.provider_details)
        if cost is None:
            continue
        total += cost
        found = True
    return total if found else None


def split_provider_compaction_usage(usage: RunUsage) -> tuple[RunUsage, RunUsage | None]:
    """*usage* split into the turn's own share and what provider-side compaction spent inside it.

    Anthropic reports compaction iterations separately, and pydantic-ai adds them back into the
    request totals (keeping them in ``details`` as ``compaction_*``); carapace counts them under the
    ``compaction`` category like its own summaries. Providers that report nothing stay whole.
    """
    details = usage.details
    if not details.get("compaction_iterations"):
        return usage, None
    cache_write = details.get("compaction_cache_creation_input_tokens", 0)
    cache_read = details.get("compaction_cache_read_input_tokens", 0)
    one_hour = details.get("compaction_ephemeral_1h_input_tokens")
    compaction = RunUsage(
        input_tokens=details.get("compaction_input_tokens", 0) + cache_write + cache_read,
        cache_write_tokens=cache_write,
        cache_read_tokens=cache_read,
        output_tokens=details.get("compaction_output_tokens", 0),
        details={"ephemeral_1h_input_tokens": one_hour} if one_hour else {},
    )
    own = replace(
        usage,
        input_tokens=usage.input_tokens - compaction.input_tokens,
        cache_write_tokens=usage.cache_write_tokens - cache_write,
        cache_read_tokens=usage.cache_read_tokens - cache_read,
        output_tokens=usage.output_tokens - compaction.output_tokens,
        details={k: v for k, v in details.items() if not k.startswith("compaction_")},
    )
    return own, compaction


@dataclass(init=False)
class RunUsageRecorder(AbstractCapability[Any]):
    """Records a run's usage into *tracker* response by response, as the run's own count grows, instead of once
    at its end: a run cut off by a kill or a failure still leaves its finished requests counted.

    It records the growth of ``ctx.usage``, so the parts add up to the run's total whatever the run counts in it
    (attempts, provider compaction). The provider-reported cost is taken from each response as it arrives, not
    from the run's messages afterwards: compaction inside the run may have folded some of them away by then.
    """

    def __init__(self, tracker: UsageTracker, model: AvailableModelEntry, category: str) -> None:
        self._tracker = tracker
        self._model = model
        self._category = category
        self._recorded = RunUsage()

    async def after_model_request(
        self, ctx: RunContext[Any], *, request_context: ModelRequestContext, response: ModelResponse
    ) -> ModelResponse:
        self.record_growth(ctx.usage, cost_usd=provider_cost_usd_from_messages([response]))
        return response

    def record_growth(self, usage: RunUsage, *, cost_usd: Decimal | None = None) -> None:
        """Record what *usage*, the run's count so far, added since the last call; call it with the run's final
        usage once the run is done."""
        grown = usage - self._recorded
        # A deep copy: ``incr`` adds to the ``details`` dict in place, which a shallow copy would share.
        self._recorded = deepcopy(usage)
        if not grown.has_values() and cost_usd is None:
            return
        own, compaction = split_provider_compaction_usage(grown)
        self._tracker.record(self._model, self._category, own, cost_usd=cost_usd)
        if compaction is not None:
            # A charged cost covers the whole response.
            self._tracker.record(
                self._model, "compaction", compaction, cost_usd=None if cost_usd is None else Decimal(0)
            )


class RequestCost(BaseModel):
    """What a single model request cost, in the terms of CostSplit."""

    # Both None when the model has no known pricing and the provider reported no cost.
    cost_usd: Decimal | None
    equivalent_cost_usd: Decimal | None
    # What the provider itself reported, if it did (OpenRouter, for example).
    provider_cost_usd: Decimal | None


def request_cost(model: AvailableModelEntry, response: ModelResponse) -> RequestCost:
    """Price one response of *model*, whose name the API may report differently."""
    provider_cost = provider_cost_usd_from_messages([response])
    equivalent = price_for_usage(model, response.usage) if provider_cost is None else provider_cost
    return RequestCost(
        cost_usd=None if equivalent is None else cost_split(model.origin, equivalent).actual,
        equivalent_cost_usd=equivalent,
        provider_cost_usd=provider_cost,
    )


class UsageTracker(BaseModel):
    models: dict[str, ModelUsage] = {}
    # Of every model ID the usage is keyed by.
    origins: dict[str, ModelOrigin] = {}
    categories: dict[str, ModelUsage] = {}
    category_by_model: dict[str, dict[str, ModelUsage]] = {}
    tool_calls: int = 0
    _on_change: Callable[[], None] | None = PrivateAttr(default=None)

    def observe(self, on_change: Callable[[], None]) -> None:
        """Call *on_change* after every change of the totals."""
        self._on_change = on_change

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def record(
        self, model: AvailableModelEntry, category: str, usage: RunUsage, *, cost_usd: Decimal | None = None
    ) -> None:
        """Add *usage*, priced now. *cost_usd* is what the provider charged for it, if it said so."""
        model_id = model.model_id
        cost = (price_for_usage(model, usage) if cost_usd is None else cost_usd) or Decimal(0)
        of_model = [
            by_model.setdefault(model_id, ModelUsage(equivalent_cost_usd=Decimal(0)))
            for by_model in (self.models, self.category_by_model.setdefault(category, {}))
        ]
        for bucket in of_model:
            # Usage from before costs were stored gets its cost now, so that the new one can be added to it.
            stored = bucket.equivalent_cost_usd
            bucket.equivalent_cost_usd = cost + (
                _price_of_old_usage(self.origins[model_id], bucket) if stored is None else stored
            )
        for bucket in (*of_model, self.categories.setdefault(category, ModelUsage())):
            _merge_run_usage_into_bucket(bucket, usage)
            _merge_cost_into_bucket(bucket, cost_usd)
        self.origins[model_id] = model.origin
        self._changed()

    def record_tool_call(self) -> None:
        self.tool_calls += 1
        self._changed()

    @property
    def total_input(self) -> int:
        return sum(m.input_tokens for m in self.models.values())

    @property
    def total_output(self) -> int:
        return sum(m.output_tokens for m in self.models.values())

    @property
    def has_subscription_usage(self) -> bool:
        return any(origin.is_subscription for origin in self.origins.values())

    def cost_by_model(self) -> dict[str, CostSplit]:
        return {model_key: usage_cost(self.origins[model_key], u) for model_key, u in self.models.items()}

    def cost_by_category(self) -> dict[str, CostSplit]:
        """Cost per usage category, priced per model since a category can span several."""
        return {
            category: sum((usage_cost(self.origins[model_key], u) for model_key, u in by_model.items()), CostSplit())
            for category, by_model in self.category_by_model.items()
        }

    def total_cost(self) -> CostSplit:
        return sum(self.cost_by_model().values(), CostSplit())


BudgetMetric = Literal["input", "output", "cost", "equivalent_cost", "tool_calls", "autonomy"]


class BudgetGauge(BaseModel):
    key: BudgetMetric
    label: str
    current_value: str
    current_amount: float | None = None
    # None for a gauge shown without a limit (the equivalent cost of subscription usage).
    limit_value: str | None
    remaining_value: str | None = None
    fill_pct: float
    reached: bool
    unavailable_reason: str | None = None


class SessionBudgetExceededError(RuntimeError):
    """Raised when at least one of *gauges* has reached its limit."""

    def __init__(self, gauges: list[BudgetGauge]) -> None:
        reached = [gauge for gauge in gauges if gauge.reached]
        if not reached:
            raise ValueError("SessionBudgetExceededError needs at least one reached budget gauge")
        super().__init__(_budget_exceeded_message(reached))
        self.gauges = gauges


def _budget_exceeded_message(reached: list[BudgetGauge]) -> str:
    usage = "; ".join(
        f"{gauge.label.lower()}: {gauge.unavailable_reason}"
        if gauge.unavailable_reason
        else f"{gauge.label.lower()} {gauge.current_value} / {gauge.limit_value}"
        for gauge in reached
    )
    # Every metric key is itself an accepted ``/budget`` argument.
    commands = ", ".join(f"/budget {gauge.key} N" for gauge in reached)
    return f"Session budget reached: {usage}. Raise the limit to continue: {commands}"


def _format_token_count(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M tokens"
    if value >= 1_000:
        return f"{value / 1_000:.1f}k tokens"
    return f"{value} tokens"


def _format_usd(value: Decimal) -> str:
    return f"${value:.4f}"


def _format_tool_calls(value: int) -> str:
    suffix = "call" if value == 1 else "calls"
    return f"{value:,} tool {suffix}"


def usage_budget_gauges(tracker: UsageTracker, budget: SessionBudget) -> list[BudgetGauge]:
    """Gauges of the session totals: one per set limit, plus the equivalent cost of subscription usage."""
    gauges: list[BudgetGauge] = []
    input_tokens_limit = budget.input_tokens
    output_tokens_limit = budget.output_tokens
    cost_limit = budget.cost_usd
    equivalent_cost_limit = budget.equivalent_cost_usd
    tool_calls_limit = budget.tool_calls

    if input_tokens_limit is not None:
        current = tracker.total_input
        remaining = max(0, input_tokens_limit - current)
        fill_pct = min(100.0, (100.0 * current / input_tokens_limit)) if input_tokens_limit > 0 else 0.0
        gauges.append(
            BudgetGauge(
                key="input",
                label="Input",
                current_value=_format_token_count(current),
                current_amount=float(current),
                limit_value=_format_token_count(input_tokens_limit),
                remaining_value=_format_token_count(remaining),
                fill_pct=round(fill_pct, 1),
                reached=current >= input_tokens_limit,
            )
        )

    if output_tokens_limit is not None:
        current = tracker.total_output
        remaining = max(0, output_tokens_limit - current)
        fill_pct = min(100.0, (100.0 * current / output_tokens_limit)) if output_tokens_limit > 0 else 0.0
        gauges.append(
            BudgetGauge(
                key="output",
                label="Output",
                current_value=_format_token_count(current),
                current_amount=float(current),
                limit_value=_format_token_count(output_tokens_limit),
                remaining_value=_format_token_count(remaining),
                fill_pct=round(fill_pct, 1),
                reached=current >= output_tokens_limit,
            )
        )

    show_equivalent_cost = equivalent_cost_limit is not None or tracker.has_subscription_usage
    if cost_limit is not None or show_equivalent_cost:
        cost = tracker.total_cost()
        if cost_limit is not None:
            gauges.append(_cost_gauge("cost", "Cost", cost.actual, cost_limit))
        # Subscription usage has no actual cost, so its equivalent cost shows even without a limit.
        if show_equivalent_cost:
            gauges.append(_cost_gauge("equivalent_cost", "Equivalent cost", cost.equivalent, equivalent_cost_limit))

    if tool_calls_limit is not None:
        current = tracker.tool_calls
        remaining = max(0, tool_calls_limit - current)
        fill_pct = min(100.0, (100.0 * current / tool_calls_limit)) if tool_calls_limit > 0 else 0.0
        gauges.append(
            BudgetGauge(
                key="tool_calls",
                label="Tool Calls",
                current_value=_format_tool_calls(current),
                current_amount=float(current),
                limit_value=_format_tool_calls(tool_calls_limit),
                remaining_value=_format_tool_calls(remaining),
                fill_pct=round(fill_pct, 1),
                reached=current >= tool_calls_limit,
            )
        )

    return gauges


def _cost_gauge(key: BudgetMetric, label: str, current: Decimal, limit: Decimal | None) -> BudgetGauge:
    return BudgetGauge(
        key=key,
        label=label,
        current_value=_format_usd(current),
        current_amount=float(current),
        limit_value=None if limit is None else _format_usd(limit),
        remaining_value=None if limit is None else _format_usd(max(Decimal(0), limit - current)),
        fill_pct=0.0 if limit is None else round(min(100.0, float(Decimal(100) * current / limit)), 1),
        reached=limit is not None and current >= limit,
    )


def autonomy_budget_gauge(streak: int, limit: int) -> BudgetGauge:
    """Gauge for the autonomy limit. Display only: unlike the other budgets it never blocks an LLM call."""
    return BudgetGauge(
        key="autonomy",
        label="Autonomy",
        current_value=_format_tool_calls(streak),
        current_amount=float(streak),
        limit_value=_format_tool_calls(limit),
        remaining_value=_format_tool_calls(max(0, limit - streak)),
        fill_pct=round(min(100.0, 100.0 * streak / limit), 1),
        reached=streak >= limit,
    )


def usage_budget_exceeded_error(tracker: UsageTracker, budget: SessionBudget) -> SessionBudgetExceededError | None:
    gauges = usage_budget_gauges(tracker, budget)
    return SessionBudgetExceededError(gauges) if any(gauge.reached for gauge in gauges) else None


def agent_request_limit(autonomy_limit: int | None) -> int | None:
    """Model requests one agent run may make; ``None`` (no autonomy limit) turns loop protection off."""
    # Stopgap for model loops the per-tool-call autonomy streak doesn't catch, e.g. calls that fail
    # argument validation and never reach a tool. It replaces pydantic-ai's implicit limit of 50.
    return None if autonomy_limit is None else 3 * autonomy_limit


def usage_limits_for_remaining_budget(
    tracker: UsageTracker,
    *,
    output_tokens_limit: int | None,
    request_limit: int | None,
) -> UsageLimits:
    """Translate the remaining session output budget into PydanticAI usage limits.

    Always explicit: without limits pydantic-ai would apply its own default request limit.
    """
    remaining_output = None if output_tokens_limit is None else max(0, output_tokens_limit - tracker.total_output)
    return UsageLimits(output_tokens_limit=remaining_output, request_limit=request_limit)


LlmSource = Literal["agent", "sentinel", "titler", "compaction", "memory"]
LlmRequestPhase = Literal["processing_prompt", "thinking", "generating", "tool_call"]
LlmRequestOutcome = Literal["completed", "interrupted", "failed"]
UnfinishedOutcome = Literal["interrupted", "failed"]
LlmContextStatus = Literal["running", "completed", "failed", "interrupted"]
CompactionTarget = Literal["agent", "sentinel"]

_llm_request_sink: ContextVar[LlmRequestObserver | None] = ContextVar(
    "llm_request_sink",
    default=None,
)
_current_llm_request_state: ContextVar[LlmRequestState | None] = ContextVar(
    "current_llm_request_state",
    default=None,
)
_current_llm_context: ContextVar[LlmContext | None] = ContextVar("current_llm_context", default=None)


class LlmRequestState(BaseModel):
    request_id: str
    source: LlmSource
    # The turn and the span the request started in; None outside a turn.
    turn_id: str | None = None
    span_id: str | None = None
    model_name: str | None = None
    started_at: datetime
    phase: LlmRequestPhase = "processing_prompt"
    # The first streamed part of any kind (thinking, text, tool call): ends the wait for the model.
    first_token_at: datetime | None = None
    first_thinking_at: datetime | None = None
    last_thinking_at: datetime | None = None
    first_text_at: datetime | None = None
    # The tool whose call the model is writing, while the phase is tool_call.
    tool_name: str | None = None
    # Characters of thinking, text and tool-call arguments streamed so far: a live estimate of the
    # output tokens, which the provider only reports once the response is complete.
    streamed_chars: int = 0


class LlmContext(BaseModel):
    """One request to a model as it was sent, plus its outcome (see GLOSSARY.md: LLM Context)."""

    request_id: str
    role: LlmSource
    # Only for the compaction role: whose model history or shadow conversation was compacted.
    compaction_target: CompactionTarget | None = None
    # The carapace model id (provider:model) the request was priced with, not the API model name.
    model_name: str
    status: LlmContextStatus
    started_at: datetime
    completed_at: datetime | None = None
    instructions: list[InstructionPart]
    messages: list[ModelMessage]
    tool_definitions: list[ToolDefinition]
    response: ModelResponse | None = None
    error: str | None = None
    # Priced when the response arrives, like the usage tracker prices at record time.
    cost: RequestCost | None = None


class LlmRequestObserver(Protocol):
    async def on_request_started(self, state: LlmRequestState) -> None: ...

    async def on_request_progress(self, state: LlmRequestState) -> None: ...

    async def on_request_completed(self, record: LlmRequestRecord) -> None: ...

    async def on_context(self, context: LlmContext) -> None: ...

    async def on_context_failed(self, role: LlmSource, error: str) -> None: ...


@contextmanager
def llm_request_sink_scope(sink: LlmRequestObserver | None) -> Any:
    token = _llm_request_sink.set(sink)
    try:
        yield
    finally:
        _llm_request_sink.reset(token)


async def fail_llm_context(role: LlmSource, error: str) -> None:
    """Mark *role*'s latest LLM context failed if the failure cut it short.

    For failures the request itself only sees as a cancellation: a timeout around the run, or a
    streamed request, whose provider errors surface in the stream consumer while pydantic-ai cancels
    the request task.
    """
    sink = _llm_request_sink.get()
    if sink is not None:
        await sink.on_context_failed(role, error)


def current_llm_request_state() -> LlmRequestState | None:
    return _current_llm_request_state.get()


def note_llm_stream_event(
    state: LlmRequestState,
    event: PartStartEvent | PartDeltaEvent,
    *,
    is_output_tool: Callable[[str], bool] = lambda _name: False,
    ts: datetime | None = None,
) -> None:
    """Stamp *event* on the request's phases and streamed-chars counter.

    An output tool's call is the run's answer (an unattended agent's report, the sentinel's verdict),
    so writing it counts as generating, not as a tool call.
    """
    when = ts or datetime.now(tz=UTC)
    if state.first_token_at is None:
        state.first_token_at = when
    match event:
        case (
            PartStartEvent(part=ThinkingPart(content=str(chunk)))
            | PartDeltaEvent(delta=ThinkingPartDelta(content_delta=str(chunk)))
        ) if chunk:
            if state.first_thinking_at is None:
                state.first_thinking_at = when
            state.last_thinking_at = when
            state.phase = "thinking"
            state.tool_name = None
            state.streamed_chars += len(chunk)
        case (
            PartStartEvent(part=TextPart(content=str(chunk)))
            | PartDeltaEvent(delta=TextPartDelta(content_delta=str(chunk)))
        ) if chunk:
            if state.first_text_at is None:
                state.first_text_at = when
            state.phase = "generating"
            state.tool_name = None
            state.streamed_chars += len(chunk)
        case PartStartEvent(part=ToolCallPart() as part):
            output = is_output_tool(part.tool_name)
            state.phase = "generating" if output else "tool_call"
            state.tool_name = None if output else part.tool_name
            # Streamed arguments are partial JSON text, which args_as_json_str would not pass through as is.
            if isinstance(part.args, str):
                state.streamed_chars += len(part.args)
            elif part.args:
                state.streamed_chars += len(part.args_as_json_str())
        case PartDeltaEvent(delta=ToolCallPartDelta(args_delta=delta)):
            if delta:
                state.streamed_chars += len(delta) if isinstance(delta, str) else len(json.dumps(delta))


class InputShapeRatios(BaseModel):
    """Relative shares of estimated tiktoken mass per bucket (sum ≈ 1). Not billing tokens."""

    system: float = 0.0
    user: float = 0.0
    assistant: float = 0.0
    tool_calls: float = 0.0
    tool_returns: float = 0.0
    other: float = 0.0


class LlmRequestRecord(BaseModel):
    ts: datetime
    request_id: str | None = None
    source: LlmSource
    turn_id: str | None = None
    span_id: str | None = None
    model_name: str | None = None
    outcome: LlmRequestOutcome = "completed"
    input_tokens: int = 0
    output_tokens: int = 0
    # None on records written before these counts were kept: unknown, not zero.
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    # None on interrupted requests and on records written before costs were kept.
    cost: RequestCost | None = None
    started_at: datetime | None = None
    first_token_at: datetime | None = None
    first_thinking_at: datetime | None = None
    last_thinking_at: datetime | None = None
    first_text_at: datetime | None = None
    completed_at: datetime | None = None
    reasoning_tokens: int | None = None
    usage_details: dict[str, int] = Field(default_factory=dict)
    input_shape: InputShapeRatios | None = None


class LlmRequestLog(BaseModel):
    records: list[LlmRequestRecord] = Field(default_factory=list)


def unfinished_request_record(
    state: LlmRequestState, outcome: UnfinishedOutcome, *, ts: datetime | None = None
) -> LlmRequestRecord:
    """The record of a request that ended without a response: only its timestamps, no usage or cost."""
    when = ts or datetime.now(tz=UTC)
    return LlmRequestRecord(
        ts=when,
        request_id=state.request_id,
        source=state.source,
        turn_id=state.turn_id,
        span_id=state.span_id,
        model_name=state.model_name,
        outcome=outcome,
        started_at=state.started_at,
        first_token_at=state.first_token_at,
        first_thinking_at=state.first_thinking_at,
        last_thinking_at=state.last_thinking_at,
        first_text_at=state.first_text_at,
    )


def last_record_for_source(
    log: LlmRequestLog,
    source: LlmSource,
    *,
    include_interrupted: bool = False,
) -> LlmRequestRecord | None:
    for rec in reversed(log.records):
        if rec.source != source:
            continue
        if include_interrupted:
            return rec
        if rec.outcome == "completed":
            return rec
    return None


class _BreakdownPct(TypedDict):
    """Percent of tiktoken mass across prompt buckets only (sum 100). Not derived from API token counts."""

    system: float | None
    user: float | None
    assistant: float | None
    tool_calls: float | None
    tool_returns: float | None
    other: float | None


class UsageLastRequestRow(TypedDict):
    source: LlmSource
    input_tokens: int
    output_tokens: int
    context_size: int
    ttft_ms: int | None
    total_duration_ms: int | None
    reasoning_duration_ms: int | None
    reasoning_tokens: int | None
    breakdown_pct: _BreakdownPct


class UsageContextRow(UsageLastRequestRow):
    """A last-request row with the context window it was measured against."""

    context_cap_tokens: int
    context_used_pct: float


class ModelCost(BaseModel):
    """A model's cost as one number: subscription models show their equivalent cost, marked as such."""

    cost: Decimal
    subscription: bool


class SessionUsageDetails(BaseModel):
    """The session's usage breakdown, as ``/usage`` and ``GET /api/sessions/{id}/usage`` show it."""

    models: dict[str, ModelUsage]
    categories: dict[str, ModelUsage]
    total_input: int
    total_output: int
    total_tool_calls: int
    model_costs: dict[str, ModelCost]
    category_costs: dict[str, CostSplit]
    total_cost: CostSplit
    budget_gauges: list[BudgetGauge]
    last_llm_agent: UsageContextRow | None
    last_llm_sentinel: UsageContextRow | None


def _duration_ms(start: datetime | None, end: datetime | None) -> int | None:
    if start is None or end is None:
        return None
    return max(0, int((end - start).total_seconds() * 1000))


class TurnGenerationStats(TypedDict):
    input_tokens: int
    output_tokens: int
    ttft_ms: int | None
    generation_ms: int | None


def aggregate_turn_generation(records: list[LlmRequestRecord]) -> TurnGenerationStats:
    """Turn-level generation stats over the turn's completed agent requests (all provider-reported).

    Token totals are summed across requests (the model bills each round's input + output). ``ttft_ms``
    is the turn's first request's prompt→first-token wait. ``generation_ms`` sums each request's decode
    window (first token → completion); the gaps between requests are tool execution and are excluded,
    so a tok/s derived from it reflects decode speed, not how long tools ran.
    """
    agent = [r for r in records if r.source == "agent" and r.outcome == "completed"]
    input_tokens = sum(r.input_tokens for r in agent)
    output_tokens = sum(r.output_tokens for r in agent)
    ttft_ms = _duration_ms(agent[0].started_at, agent[0].first_text_at) if agent else None
    generation_ms: int | None = None
    for rec in agent:
        decode = _duration_ms(rec.first_text_at, rec.completed_at)
        if decode is not None:
            generation_ms = (generation_ms or 0) + decode
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "ttft_ms": ttft_ms,
        "generation_ms": generation_ms,
    }


def _normalize_reasoning_tokens(details: dict[str, int]) -> int | None:
    exact = details.get("reasoning_tokens")
    if isinstance(exact, int):
        return exact
    for key in sorted(details):
        value = details[key]
        if not isinstance(value, int):
            continue
        normalized = key.lower().replace(".", "_")
        if "reasoning" in normalized and "token" in normalized:
            return value
    return None


def usage_last_request_row(rec: LlmRequestRecord | None) -> UsageLastRequestRow | None:
    """API fields from provider; breakdown_pct = tiktoken input-shape ratios as percentages (sum 100)."""
    if rec is None:
        return None
    inp, out = rec.input_tokens, rec.output_tokens
    reasoning_end = rec.first_text_at or rec.completed_at
    if rec.input_shape is not None:
        s = rec.input_shape
        breakdown_pct: _BreakdownPct = {
            "system": 100.0 * s.system,
            "user": 100.0 * s.user,
            "assistant": 100.0 * s.assistant,
            "tool_calls": 100.0 * s.tool_calls,
            "tool_returns": 100.0 * s.tool_returns,
            "other": 100.0 * s.other,
        }
    else:
        breakdown_pct = {
            "system": None,
            "user": None,
            "assistant": None,
            "tool_calls": None,
            "tool_returns": None,
            "other": None,
        }
    return {
        "source": rec.source,
        "input_tokens": inp,
        "output_tokens": out,
        "context_size": inp + out,
        "ttft_ms": _duration_ms(rec.started_at, rec.first_text_at),
        "total_duration_ms": _duration_ms(rec.started_at, rec.completed_at),
        "reasoning_duration_ms": _duration_ms(rec.first_thinking_at, reasoning_end),
        "reasoning_tokens": rec.reasoning_tokens,
        "breakdown_pct": breakdown_pct,
    }


def gauge_breakdown_pct_dict(rec: LlmRequestRecord | None) -> dict[str, float] | None:
    """Shape percents for the web token gauge (all six keys, sum 100). ``None`` if no tiktoken shape."""
    row = usage_last_request_row(rec)
    if row is None:
        return None
    b = row["breakdown_pct"]
    if all(v is None for v in b.values()):
        return None
    return {k: float(v) for k, v in b.items() if isinstance(v, (int, float))}


def _encoding_for_model(model_name: str | None) -> tiktoken.Encoding:
    key = (model_name or "").lower()
    if any(x in key for x in ("gpt-4o", "gpt-5", "o1", "o3", "o4")):
        return tiktoken.get_encoding("o200k_base")
    return tiktoken.get_encoding("cl100k_base")


def _count_text(enc: tiktoken.Encoding, text: str) -> int:
    if not text:
        return 0
    return len(enc.encode(text))


def _blob(x: Any) -> str:
    try:
        return json.dumps(x, sort_keys=True, default=str)
    except TypeError:
        return str(x)


# ponytail: flat per-item estimate instead of tokenizing the (base64) payload. 1,600 is about
# Claude's ceiling for one image after resizing; Gemini bills less. Parse dimensions or go per
# provider if this estimate ever needs to be precise.
_MEDIA_ITEM_TOKENS = 1_600

_BUCKET_KEYS = ("system", "user", "assistant", "tool_calls", "tool_returns", "other")


@dataclass
class _MessageBuckets:
    """Message text per bucket, tokenized later, plus the media items that count as a flat estimate."""

    text: dict[str, str] = field(default_factory=lambda: dict.fromkeys(_BUCKET_KEYS, ""))
    media_items: int = 0


def _split_media(content: Any) -> tuple[Any, int]:
    """``content`` without its multimodal items, and how many there were."""
    if isinstance(content, MULTI_MODAL_CONTENT_TYPES):
        return "", 1
    if isinstance(content, list | tuple):
        text_items = [item for item in content if not isinstance(item, MULTI_MODAL_CONTENT_TYPES)]
        return text_items, len(content) - len(text_items)
    return content, 0


def _user_prompt_blob(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts: list[str] = []
        for item in content:
            parts.append(_blob(item))
        return "\n".join(parts)
    return _blob(content)


def _tool_return_blob(content: Any) -> str:
    return _blob(content)


def _accumulate_request_part(part: ModelRequestPart, buckets: _MessageBuckets) -> None:
    text = buckets.text
    if isinstance(part, SystemPromptPart):
        text["system"] += part.content + "\n"
    elif isinstance(part, UserPromptPart):
        content, media_items = _split_media(part.content)
        text["user"] += _user_prompt_blob(content) + "\n"
        buckets.media_items += media_items
    elif isinstance(part, ToolReturnPart):
        content, media_items = _split_media(part.content)
        text["tool_returns"] += f"{part.tool_name}\n{_tool_return_blob(content)}\n"
        buckets.media_items += media_items
    elif isinstance(part, RetryFeedbackPart):
        text["user"] += part.model_response() + "\n"


def _accumulate_response_part(part: ModelResponsePart, buckets: _MessageBuckets) -> None:
    text = buckets.text
    if isinstance(part, TextPart | ThinkingPart):
        text["assistant"] += part.content + "\n"
    elif isinstance(part, CompactionPart):
        if part.content:
            text["assistant"] += part.content + "\n"
    elif isinstance(part, ToolCallPart | NativeToolCallPart):
        text["tool_calls"] += f"{part.tool_name}\n{part.args_as_json_str()}\n"
    elif isinstance(part, NativeToolReturnPart):
        text["tool_returns"] += f"{part.tool_name}\n{_tool_return_blob(part.content)}\n"
    elif isinstance(part, FilePart):
        buckets.media_items += 1
    elif isinstance(part, SpeechPart):
        text["assistant"] += (part.transcript or "") + "\n"
    else:
        assert_never(part)


def _message_buckets(messages: list[ModelMessage]) -> _MessageBuckets:
    buckets = _MessageBuckets()
    for msg in messages:
        if isinstance(msg, ModelRequest):
            for p in msg.parts:
                _accumulate_request_part(p, buckets)
            if not buckets.text["system"] and msg.instructions:
                buckets.text["system"] += msg.instructions + "\n"
        elif isinstance(msg, ModelResponse):
            for p in msg.parts:
                _accumulate_response_part(p, buckets)
    return buckets


def _bucket_token_counts(messages: list[ModelMessage], model_name: str | None) -> dict[str, int]:
    """Estimated tokens per bucket; media items land in ``other`` at their flat estimate."""
    buckets = _message_buckets(messages)
    enc = _encoding_for_model(model_name)
    counts = {k: _count_text(enc, v) for k, v in buckets.text.items()}
    counts["other"] += buckets.media_items * _MEDIA_ITEM_TOKENS
    return counts


def count_text_tokens(text: str, *, model_name: str | None = None) -> int:
    """Token estimate for a raw string, using the model's tiktoken encoding."""
    return _count_text(_encoding_for_model(model_name), text)


def count_message_tokens(messages: list[ModelMessage], *, model_name: str | None = None) -> int:
    """Token estimate for a slice of pydantic-ai history (approximate; tiktoken-based)."""
    return sum(_bucket_token_counts(messages, model_name).values())


def input_shape_ratios_from_messages(
    messages: list[ModelMessage],
    *,
    model_name: str | None,
) -> InputShapeRatios | None:
    counts = _bucket_token_counts(messages, model_name)
    total = sum(counts.values())
    if total <= 0:
        return None
    return InputShapeRatios(
        system=counts["system"] / total,
        user=counts["user"] / total,
        assistant=counts["assistant"] / total,
        tool_calls=counts["tool_calls"] / total,
        tool_returns=counts["tool_returns"] / total,
        other=counts["other"] / total,
    )


def _request_llm_context(
    request_context: ModelRequestContext,
    *,
    state: LlmRequestState,
    model_id: str,
    compaction_target: CompactionTarget | None,
) -> LlmContext:
    params = request_context.model_request_parameters
    return LlmContext(
        request_id=state.request_id,
        role=state.source,
        compaction_target=compaction_target,
        model_name=model_id,
        status="running",
        started_at=state.started_at,
        instructions=list(params.instruction_parts or []),
        # What the provider receives: the history before its latest compaction stays behind.
        messages=post_compaction_window(request_context.messages),
        tool_definitions=[*params.function_tools, *params.output_tools],
    )


def _is_output_tool(ctx: RunContext[Any], tool_name: str) -> bool:
    tool_def = ctx.tool_manager.get_tool_def(tool_name) if ctx.tool_manager is not None else None
    return tool_def is not None and tool_def.kind == "output"


@dataclass
class LlmRequestLogCapability(AbstractCapability[AgentDepsT]):
    """Report every model request to the session sink: activity, usage record and LLM context.

    Its ``on_event`` hook makes pydantic-ai stream every run that carries it, with or without an
    ``event_stream_handler``: only a streamed request shows when the first token, thinking and text
    arrived, and the turn timeline needs those phases for every role.
    """

    source: LlmSource
    # Its ID goes into the records, and the entry decides the price, never the model name in the response:
    # that is often a short or dated alias.
    model: AvailableModelEntry
    compaction_target: CompactionTarget | None = None

    def __post_init__(self) -> None:
        if (self.source == "compaction") != (self.compaction_target is not None):
            raise ValueError("compaction_target is required for the compaction role and only for it")

    async def wrap_model_request(
        self,
        ctx: RunContext[AgentDepsT],
        *,
        request_context: ModelRequestContext,
        handler: WrapModelRequestHandler,
    ) -> ModelResponse:
        try:
            return await handler(request_context)
        except asyncio.CancelledError:
            await self._finish_context("interrupted", error=None)
            raise
        except Exception as exc:
            await self._finish_context("failed", error=f"{type(exc).__name__}: {exc}")
            raise

    async def on_run_error(self, ctx: RunContext[AgentDepsT], *, error: BaseException) -> AgentRunResult[Any]:
        # Streamed, a failing request only sees its cancellation; the run sees the actual error.
        if not isinstance(error, asyncio.CancelledError):
            await fail_llm_context(self.source, f"{type(error).__name__}: {error}")
        raise error

    async def _finish_context(self, status: LlmContextStatus, *, error: str | None) -> None:
        context = _current_llm_context.get()
        if context is None or context.status != "running":
            return
        context = context.model_copy(update={"status": status, "error": error, "completed_at": datetime.now(tz=UTC)})
        _current_llm_context.set(context)
        if (sink := _llm_request_sink.get()) is not None:
            await sink.on_context(context)

    async def on_event(self, ctx: RunContext[AgentDepsT], *, event: AgentStreamEvent) -> None:
        if isinstance(event, PartStartEvent | PartDeltaEvent) and (state := _current_llm_request_state.get()):
            note_llm_stream_event(state, event, is_output_tool=partial(_is_output_tool, ctx))
            if (sink := _llm_request_sink.get()) is not None:
                await sink.on_request_progress(state)

    async def before_model_request(
        self,
        ctx: RunContext[AgentDepsT],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        sink = _llm_request_sink.get()
        turn_id, span_id = current_span_ref() or (None, None)
        state = LlmRequestState(
            request_id=secrets.token_hex(8),
            source=self.source,
            turn_id=turn_id,
            span_id=span_id,
            model_name=self.model.model_id,
            started_at=datetime.now(tz=UTC),
        )
        _current_llm_request_state.set(state)
        context = _request_llm_context(
            request_context, state=state, model_id=self.model.model_id, compaction_target=self.compaction_target
        )
        _current_llm_context.set(context)
        if sink is not None:
            # The live state: stream events keep stamping its phases while the request runs.
            await sink.on_request_started(state)
            await sink.on_context(context)
        return request_context

    async def after_model_request(
        self,
        ctx: RunContext[AgentDepsT],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        sink = _llm_request_sink.get()
        state = _current_llm_request_state.get()
        usage = response.usage
        details = {k: v for k, v in (usage.details or {}).items() if isinstance(v, int)}
        api_model_name = response.model_name or request_context.model.model_name
        # The provider receives nothing before its latest compaction, though the history keeps it.
        shape = input_shape_ratios_from_messages(
            post_compaction_window(request_context.messages),
            model_name=api_model_name,
        )
        completed_at = datetime.now(tz=UTC)
        if state is None:
            state = LlmRequestState(
                request_id=secrets.token_hex(8),
                source=self.source,
                model_name=self.model.model_id,
                started_at=completed_at,
            )
        cost = request_cost(self.model, response)
        record = LlmRequestRecord(
            ts=completed_at,
            request_id=state.request_id,
            source=self.source,
            turn_id=state.turn_id,
            span_id=state.span_id,
            model_name=self.model.model_id,
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            cost=cost,
            started_at=state.started_at,
            first_token_at=state.first_token_at,
            first_thinking_at=state.first_thinking_at,
            last_thinking_at=state.last_thinking_at,
            first_text_at=state.first_text_at,
            completed_at=completed_at,
            reasoning_tokens=_normalize_reasoning_tokens(details),
            usage_details=details,
            input_shape=shape,
        )
        _current_llm_request_state.set(None)
        if sink is not None:
            await sink.on_request_completed(record)
        if (context := _current_llm_context.get()) is not None:
            context = context.model_copy(
                update={
                    "status": "completed",
                    "response": response,
                    "completed_at": completed_at,
                    "cost": cost,
                }
            )
            _current_llm_context.set(context)
            if sink is not None:
                await sink.on_context(context)
        return response

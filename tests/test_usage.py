from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from genai_prices.types import ModelPrice, Tier, TieredPrices
from pydantic_ai.messages import ModelRequest, ModelResponse
from pydantic_ai.usage import RequestUsage, RunUsage

from carapace.model_catalog import CatalogModel, TokenPrice
from carapace.models.config import AvailableModelEntry, ModelOrigin
from carapace.models.session import SessionBudget
from carapace.usage import (
    CostSplit,
    SessionBudgetExceededError,
    UsageTracker,
    agent_request_limit,
    list_token_price,
    price_for_usage,
    provider_cost_usd_from_messages,
    request_cost,
    usage_budget_exceeded_error,
    usage_budget_gauges,
    usage_limits_for_remaining_budget,
)
from tests.model_entries import model_entry

_ONLY_INPUT = RunUsage(input_tokens=1_000_000, requests=1)


def test_record_accumulates_tokens_across_events() -> None:
    t = UsageTracker()
    t.record(
        model_entry("m"),
        "agent",
        RunUsage(input_tokens=100, output_tokens=50, requests=1),
    )
    assert t.categories["agent"].input_tokens == 100
    assert t.categories["agent"].output_tokens == 50
    t.record(model_entry("m"), "agent", RunUsage(input_tokens=10, output_tokens=5, requests=1))
    assert t.categories["agent"].input_tokens == 110
    assert t.categories["agent"].output_tokens == 55


def test_record_tool_call_increments_counter() -> None:
    tracker = UsageTracker()

    tracker.record_tool_call()
    tracker.record_tool_call()

    assert tracker.tool_calls == 2


def test_category_by_model_splits_per_category() -> None:
    t = UsageTracker()
    t.record(
        model_entry("anthropic:claude-haiku-4-5"),
        "agent",
        RunUsage(input_tokens=100, output_tokens=50, requests=2),
    )
    t.record(
        model_entry("anthropic:claude-haiku-4-5"),
        "title",
        RunUsage(input_tokens=10, output_tokens=5, requests=1),
    )
    assert t.models["anthropic:claude-haiku-4-5"].input_tokens == 110
    assert t.category_by_model["agent"]["anthropic:claude-haiku-4-5"].input_tokens == 100
    assert t.category_by_model["title"]["anthropic:claude-haiku-4-5"].input_tokens == 10


def test_provider_cost_usd_from_messages_sums_response_costs() -> None:
    messages = [
        ModelRequest(parts=[]),
        ModelResponse(parts=[], provider_details={"cost": 0.0012}),
        ModelResponse(parts=[], provider_details={"cost": "0.0034"}),
        ModelResponse(parts=[], provider_details={"cost": True}),
        ModelResponse(parts=[]),
    ]

    assert provider_cost_usd_from_messages(messages) == Decimal("0.0046")


def test_estimated_cost_uses_provider_cost_when_available() -> None:
    t = UsageTracker()
    t.record(
        model_entry("openrouter:openai/gpt-5.2"),
        "agent",
        RunUsage(input_tokens=100, output_tokens=50, requests=1),
        cost_usd=Decimal("0.0123"),
    )

    cost = CostSplit(actual=Decimal("0.0123"), equivalent=Decimal("0.0123"))
    assert t.cost_by_model()["openrouter:openai/gpt-5.2"] == cost
    assert t.total_cost() == cost
    assert t.cost_by_category()["agent"] == cost


def test_a_charged_cost_counts_for_its_request_and_the_price_for_the_others() -> None:
    model = model_entry("openrouter:anthropic/claude-haiku-4.5")
    t = UsageTracker()
    t.record(model, "agent", _ONLY_INPUT, cost_usd=Decimal("0.0123"))
    t.record(model, "agent", _ONLY_INPUT)

    price = list_token_price(model.origin)
    assert price is not None
    assert t.total_cost().actual == Decimal("0.0123") + price.input
    assert t.cost_by_category() == {"agent": t.total_cost()}
    assert t.models[model.model_id].cost_usd == Decimal("0.0123")


def test_a_key_of_your_own_at_openrouter_counts_what_its_provider_bills() -> None:
    fee = ModelResponse(parts=[], provider_details={"cost": 0.01, "is_byok": True, "upstream_inference_cost": 0.2})
    free = ModelResponse(parts=[], provider_details={"is_byok": True, "upstream_inference_cost": 0.3})
    resold = ModelResponse(parts=[], provider_details={"cost": 0.4, "is_byok": False, "upstream_inference_cost": 0.35})

    assert [provider_cost_usd_from_messages([response]) for response in (fee, free, resold)] == [
        Decimal("0.21"),
        Decimal("0.3"),
        Decimal("0.4"),
    ]


def test_estimated_cost_falls_back_to_provider_cost_when_pricing_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_calc_price(*_args: Any, **_kwargs: Any) -> None:
        raise LookupError

    monkeypatch.setattr("carapace.usage.calc_price", fake_calc_price)
    t = UsageTracker()
    t.record(
        model_entry("openrouter:unknown-model"),
        "agent",
        RunUsage(input_tokens=100, output_tokens=50, requests=1),
        cost_usd=Decimal("0.0123"),
    )

    assert t.cost_by_model()["openrouter:unknown-model"].actual == Decimal("0.0123")
    assert t.cost_by_category()["agent"].actual == Decimal("0.0123")


@pytest.mark.parametrize(
    ("provider", "name", "priced_as"),
    [
        ("anthropic", "claude-haiku-4-5", ("anthropic", "claude-haiku-4-5")),
        # On an OpenAI-compatible endpoint, a name that isn't OpenAI's is looked up as LiteLLM's.
        ("openai-chat", "gemini/gemini-3.5-flash", ("google-gla", "gemini-3.5-flash")),
    ],
)
def test_the_list_token_price_is_what_usage_is_priced_with(
    provider: str, name: str, priced_as: tuple[str, str]
) -> None:
    origin = ModelOrigin(provider=provider, name=name)

    price = list_token_price(origin)

    assert price is not None and price.output is not None
    assert price == list_token_price(ModelOrigin(provider=priced_as[0], name=priced_as[1]))
    # Below the threshold of every tier.
    model = model_entry(f"{provider}:{name}")
    assert price_for_usage(model, RequestUsage(input_tokens=1000)) == price.input / 1000
    assert price_for_usage(model, RequestUsage(output_tokens=1000)) == price.output / 1000


@pytest.mark.parametrize(
    ("model_price", "expected"),
    [
        (
            ModelPrice(
                input_mtok=TieredPrices(base=Decimal(2), tiers=[Tier(start=200_000, price=Decimal(4))]),
                output_mtok=Decimal(12),
            ),
            TokenPrice(input=Decimal(2), output=Decimal(12)),
        ),
        (ModelPrice(input_mtok=Decimal("0.02")), TokenPrice(input=Decimal("0.02"), output=None)),
        (ModelPrice(), None),
        (None, None),
    ],
    ids=["tiered", "only input", "not per token", "unknown"],
)
def test_the_list_token_price_is_the_base_tier_or_none(
    monkeypatch: pytest.MonkeyPatch, model_price: ModelPrice | None, expected: TokenPrice | None
) -> None:
    def fake_calc_price(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
        if model_price is None:
            raise LookupError
        return SimpleNamespace(model_price=model_price)

    monkeypatch.setattr("carapace.usage.calc_price", fake_calc_price)

    assert list_token_price(ModelOrigin(provider="openai-chat", name="m")) == expected


def test_estimated_category_cost_sums_to_model_costs_when_disjoint() -> None:
    """Each model is only used in one category → per-category prices sum to total."""
    t = UsageTracker()
    t.record(
        model_entry("google-gla:gemini-2.0-flash"),
        "sentinel",
        RunUsage(input_tokens=1000, output_tokens=100, requests=1),
    )
    t.record(
        model_entry("anthropic:claude-haiku-4-5"),
        "agent",
        RunUsage(input_tokens=500, output_tokens=50, requests=1),
    )
    total = t.total_cost()
    assert total.actual > 0
    assert sum(t.cost_by_category().values(), CostSplit()) == total


def test_usage_budget_gauges_include_tokens_and_cost() -> None:
    tracker = UsageTracker()
    tracker.record(
        model_entry("anthropic:claude-haiku-4-5"),
        "agent",
        RunUsage(input_tokens=1_000, output_tokens=250, requests=1),
    )

    gauges = usage_budget_gauges(
        tracker, SessionBudget(input_tokens=2_000, output_tokens=500, cost_usd=Decimal("1.00"))
    )

    assert [g.key for g in gauges] == ["input", "output", "cost"]
    assert gauges[0].current_value == "1.0k tokens"
    assert gauges[0].current_amount == 1_000.0
    assert gauges[1].current_value == "250 tokens"
    assert gauges[1].current_amount == 250.0
    assert gauges[2].limit_value == "$1.0000"
    assert gauges[2].current_amount is not None


def test_usage_budget_gauges_include_tool_calls() -> None:
    tracker = UsageTracker(tool_calls=3)

    gauges = usage_budget_gauges(tracker, SessionBudget(tool_calls=5))

    assert [g.key for g in gauges] == ["tool_calls"]
    assert gauges[0].current_value == "3 tool calls"
    assert gauges[0].limit_value == "5 tool calls"
    assert gauges[0].remaining_value == "2 tool calls"
    assert gauges[0].current_amount == 3.0


def test_usage_budget_exceeded_error_includes_tool_calls() -> None:
    tracker = UsageTracker(tool_calls=2)

    error = usage_budget_exceeded_error(tracker, SessionBudget(tool_calls=2))

    assert error is not None
    assert str(error) == (
        "Session budget reached: tool calls 2 tool calls / 2 tool calls. "
        "Raise the limit to continue: /budget tool_calls N"
    )


def test_usage_budget_exceeded_error_names_a_command_for_every_reached_limit() -> None:
    tracker = UsageTracker(tool_calls=2)
    tracker.record(model_entry("test:model"), "agent", RunUsage(input_tokens=1_000))

    error = usage_budget_exceeded_error(tracker, SessionBudget(input_tokens=1_000, output_tokens=500, tool_calls=2))

    assert error is not None
    assert str(error).endswith("Raise the limit to continue: /budget input N, /budget tool_calls N")


def test_session_budget_exceeded_error_requires_a_reached_gauge() -> None:
    with pytest.raises(ValueError, match="reached budget gauge"):
        SessionBudgetExceededError(usage_budget_gauges(UsageTracker(tool_calls=1), SessionBudget(tool_calls=2)))


def test_usage_budget_exceeded_error_treats_unknown_cost_pricing_as_zero() -> None:
    tracker = UsageTracker()
    tracker.record(
        model_entry("local:unknown-model"),
        "agent",
        RunUsage(input_tokens=100, output_tokens=50, requests=1),
    )

    error = usage_budget_exceeded_error(tracker, SessionBudget(cost_usd=Decimal("5.00")))

    assert error is None

    gauges = usage_budget_gauges(tracker, SessionBudget(cost_usd=Decimal("5.00")))
    assert gauges[0].current_value == "$0.0000"
    assert gauges[0].current_amount == 0.0


def test_usage_limits_for_remaining_budget_uses_remaining_output_tokens() -> None:
    tracker = UsageTracker()
    tracker.record(
        model_entry("anthropic:claude-haiku-4-5"),
        "agent",
        RunUsage(input_tokens=100, output_tokens=250, requests=1),
    )

    limits = usage_limits_for_remaining_budget(tracker, output_tokens_limit=500, request_limit=None)

    assert limits.output_tokens_limit == 250
    assert limits.request_limit is None


def test_usage_limits_for_remaining_budget_can_include_request_limit() -> None:
    tracker = UsageTracker()

    limits = usage_limits_for_remaining_budget(tracker, output_tokens_limit=None, request_limit=5)

    assert limits.request_limit == 5
    assert limits.output_tokens_limit is None


def test_usage_limits_for_remaining_budget_combines_output_and_request_limits() -> None:
    tracker = UsageTracker()
    tracker.record(
        model_entry("anthropic:claude-haiku-4-5"),
        "agent",
        RunUsage(input_tokens=100, output_tokens=250, requests=1),
    )

    limits = usage_limits_for_remaining_budget(tracker, output_tokens_limit=500, request_limit=5)

    assert limits is not None
    assert limits.output_tokens_limit == 250
    assert limits.request_limit == 5


def test_usage_limits_for_remaining_budget_is_explicit_without_any_limit() -> None:
    limits = usage_limits_for_remaining_budget(UsageTracker(), output_tokens_limit=None, request_limit=None)

    # pydantic-ai would otherwise fall back to its own default request limit.
    assert (limits.output_tokens_limit, limits.request_limit) == (None, None)


def test_agent_request_limit_is_three_times_the_autonomy_limit() -> None:
    assert agent_request_limit(100) == 300
    assert agent_request_limit(None) is None


# --- actual vs. equivalent cost (subscription models) ---

_MILLION_IN = RunUsage(input_tokens=1_000_000, output_tokens=100_000, requests=1)


def _proxied(name: str, provider: str = "openai-chat") -> AvailableModelEntry:
    return model_entry(f"{provider}:{name}", id=f"proxy:{name}")


@pytest.mark.parametrize(
    ("custom", "default_id"),
    [
        (_proxied("gemini-3.5-flash", "google-gla"), "google-gla:gemini-3.5-flash"),
        (_proxied("gemini-3.5-flash"), "google-gla:gemini-3.5-flash"),
        (_proxied("gemini/gemini-3.5-flash"), "google-gla:gemini-3.5-flash"),
        (_proxied("vertex_ai/gemini-3.5-flash", "openai"), "google-gla:gemini-3.5-flash"),
        (_proxied("anthropic/claude-haiku-4-5", "openai-responses"), "anthropic:claude-haiku-4-5"),
        (_proxied("openai/gpt-5.4"), "openai:gpt-5.4"),
    ],
)
def test_a_custom_id_costs_the_same_as_the_default_one(custom: AvailableModelEntry, default_id: str) -> None:
    tracker = UsageTracker()
    tracker.record(custom, "agent", _MILLION_IN)
    default = UsageTracker()
    default.record(model_entry(default_id), "agent", _MILLION_IN)

    assert default.total_cost().actual > 0
    assert tracker.total_cost() == default.total_cost()
    assert tracker.cost_by_category() == default.cost_by_category()


def test_a_cost_budget_stops_a_custom_id_after_it_left_the_catalog() -> None:
    tracker = UsageTracker()
    tracker.record(_proxied("gemini-3.5-flash"), "agent", _MILLION_IN)

    # The stored usage alone: nothing here knows the catalog.
    stored = UsageTracker.model_validate_json(tracker.model_dump_json())

    assert stored.total_cost() == tracker.total_cost()
    error = usage_budget_exceeded_error(stored, SessionBudget(cost_usd=Decimal("0.01")))
    assert error is not None
    assert [gauge.key for gauge in error.gauges if gauge.reached] == ["cost"]


def test_a_subscription_model_with_a_custom_id_has_only_an_equivalent_cost() -> None:
    tracker = UsageTracker()
    tracker.record(_proxied("gpt-5.4", "openai-codex"), "agent", _MILLION_IN)

    assert tracker.has_subscription_usage
    assert tracker.total_cost().actual == 0
    assert tracker.total_cost().equivalent == price_for_usage(model_entry("openai:gpt-5.4"), _MILLION_IN)


@pytest.mark.parametrize("name", ["my-own-model", "gemini/my-own-model", "hosted_vllm/my-own-model"])
def test_a_model_without_a_known_price_is_unpriced_not_free(name: str) -> None:
    entry = _proxied(name)
    assert price_for_usage(entry, RequestUsage(input_tokens=1_000)) is None
    response = ModelResponse(parts=[], usage=RequestUsage(input_tokens=1_000))
    assert request_cost(entry, response).cost_usd is None


# Has a discount for cached input and higher rates above 272k input tokens.
_TIERED = "openai:gpt-5.5"
_SHORT = RequestUsage(input_tokens=100_000, cache_read_tokens=60_000, output_tokens=2_000)
_LONG = RequestUsage(input_tokens=300_000, cache_read_tokens=60_000, output_tokens=2_000)


def _reporting(model_id: str, price: TokenPrice | None) -> AvailableModelEntry:
    """A model whose provider reports *price*."""
    entry = model_entry(model_id)
    return entry.model_copy(update={"catalog": CatalogModel(name=entry.name, price=price)})


@pytest.mark.parametrize("usage", [_SHORT, _LONG], ids=["base tier", "higher tier"])
def test_a_reported_price_keeps_the_cache_discount_and_the_tiers_of_the_list(usage: RequestUsage) -> None:
    model = model_entry(_TIERED)
    listed, price = price_for_usage(model, usage), list_token_price(model.origin)
    assert listed is not None and price is not None and price.output is not None
    # The usage is one that these matter for.
    flat = (usage.input_tokens * price.input + usage.output_tokens * price.output) / 1_000_000
    assert listed != flat

    assert price_for_usage(_reporting(_TIERED, None), usage) == listed
    assert price_for_usage(_reporting(_TIERED, price), usage) == listed
    halved = TokenPrice(input=price.input / 2, output=price.output / 2)
    assert price_for_usage(_reporting(_TIERED, halved), usage) == listed / 2


def test_input_and_output_follow_their_own_reported_price() -> None:
    price = list_token_price(model_entry(_TIERED).origin)
    assert price is not None and price.output is not None
    model = _reporting(_TIERED, TokenPrice(input=price.input * 2, output=price.output * 3))

    for usage, factor in ((RequestUsage(input_tokens=1000), 2), (RequestUsage(output_tokens=1000), 3)):
        listed = price_for_usage(model_entry(_TIERED), usage)
        assert listed is not None and price_for_usage(model, usage) == listed * factor


def test_a_price_that_only_the_provider_knows_costs_and_reaches_a_budget() -> None:
    model = _reporting("openai-chat:my-alias", TokenPrice(input=Decimal(2), output=Decimal(10)))
    tracker = UsageTracker()
    # Cached input counts in full: nothing tells its discount.
    tracker.record(model, "agent", RunUsage(input_tokens=500_000, cache_read_tokens=400_000, output_tokens=100_000))

    assert tracker.total_cost() == CostSplit(actual=Decimal(2), equivalent=Decimal(2))
    assert usage_budget_exceeded_error(tracker, SessionBudget(cost_usd=Decimal("2.01"))) is None
    assert usage_budget_exceeded_error(tracker, SessionBudget(cost_usd=Decimal(2))) is not None


def test_a_reported_price_of_zero_is_free() -> None:
    free = TokenPrice(input=Decimal(0), output=Decimal(0))

    assert price_for_usage(_reporting(_TIERED, free), _SHORT) == 0
    assert price_for_usage(_reporting("openai-chat:my-alias", free), _SHORT) == 0


def test_the_cost_of_past_usage_stays_when_the_price_changes() -> None:
    tracker = UsageTracker()
    for price in (Decimal(2), Decimal(5)):
        model = _reporting("openai-chat:my-alias", TokenPrice(input=price, output=None))
        tracker.record(model, "agent", _ONLY_INPUT)

    stored = UsageTracker.model_validate_json(tracker.model_dump_json())
    assert stored.total_cost().actual == 7
    assert stored.cost_by_category()["agent"].actual == 7


def test_requests_that_only_together_pass_a_tier_cost_the_base_rate() -> None:
    model = model_entry(_TIERED)
    price = price_for_usage(model, _SHORT)
    assert price is not None
    tracker = UsageTracker()
    for _ in range(10):
        tracker.record(model, "agent", RunUsage() + _SHORT)

    assert tracker.total_input > 272_000
    assert tracker.total_cost().actual == 10 * price


def test_usage_from_before_costs_were_stored_adds_up_with_new_usage() -> None:
    usage = {"input_tokens": 1_000_000, "requests": 4}
    charged = {"input_tokens": 10, "requests": 1, "cost_usd": "0.5"}
    models = {_API_MODEL: usage, "openrouter:unknown": charged}
    old = {
        "models": models,
        "origins": {model_id: model_entry(model_id).origin.model_dump() for model_id in models},
        "categories": {"agent": {"input_tokens": 1_000_010, "requests": 5, "cost_usd": "0.5"}},
        "category_by_model": {"agent": models},
    }
    tracker = UsageTracker.model_validate(old)
    listed = list_token_price(model_entry(_API_MODEL).origin)
    assert listed is not None
    assert tracker.total_cost().actual == listed.input + Decimal("0.5")

    # The new usage is cheaper, comes from another provider and is partly in a new category.
    new = _reporting("openai-chat:my-alias", TokenPrice(input=Decimal("0.1"), output=None)).model_copy(
        update={"id": _API_MODEL}
    )
    tracker.record(new, "agent", _ONLY_INPUT)
    tracker.record(new, "titler", _ONLY_INPUT)
    tracker.record(model_entry("openrouter:unknown"), "agent", _ONLY_INPUT, cost_usd=Decimal("0.25"))

    by_model = {model_id: cost.actual for model_id, cost in tracker.cost_by_model().items()}
    assert by_model == {_API_MODEL: listed.input + Decimal("0.2"), "openrouter:unknown": Decimal("0.75")}
    by_category = {category: cost.actual for category, cost in tracker.cost_by_category().items()}
    assert by_category == {"agent": listed.input + Decimal("0.85"), "titler": Decimal("0.1")}


_SUBSCRIPTION_MODEL = "openai-codex:gpt-5.4"
_API_MODEL = "anthropic:claude-haiku-4-5"


def _mixed_session() -> tuple[UsageTracker, Decimal, Decimal]:
    """Agent on a ChatGPT subscription, sentinel on a pay-per-token API; returns both model prices."""
    subscription_usage = RunUsage(input_tokens=100_000, output_tokens=10_000, requests=3)
    api_usage = RunUsage(input_tokens=20_000, output_tokens=1_000, requests=2)
    tracker = UsageTracker()
    tracker.record(model_entry(_SUBSCRIPTION_MODEL), "agent", subscription_usage)
    tracker.record(model_entry(_API_MODEL), "sentinel", api_usage)
    subscription_price = price_for_usage(model_entry(_SUBSCRIPTION_MODEL), subscription_usage)
    api_price = price_for_usage(model_entry(_API_MODEL), api_usage)
    assert subscription_price and api_price
    return tracker, subscription_price, api_price


def test_mixed_session_bills_only_the_pay_per_token_model() -> None:
    tracker, subscription_price, api_price = _mixed_session()

    assert tracker.has_subscription_usage
    assert tracker.total_cost() == CostSplit(actual=api_price, equivalent=api_price + subscription_price)
    assert tracker.cost_by_model() == {
        _SUBSCRIPTION_MODEL: CostSplit(actual=Decimal(0), equivalent=subscription_price),
        _API_MODEL: CostSplit(actual=api_price, equivalent=api_price),
    }
    assert tracker.cost_by_category() == {
        "agent": CostSplit(actual=Decimal(0), equivalent=subscription_price),
        "sentinel": CostSplit(actual=api_price, equivalent=api_price),
    }


def test_mixed_session_enforces_each_cost_limit_on_its_own_total() -> None:
    tracker, subscription_price, api_price = _mixed_session()
    total_equivalent = api_price + subscription_price

    # Real money is well under its limit, but the list price of everything is over its own.
    equivalent_reached = usage_budget_exceeded_error(
        tracker, SessionBudget(cost_usd=api_price * 2, equivalent_cost_usd=total_equivalent)
    )
    assert equivalent_reached is not None
    assert [gauge.key for gauge in equivalent_reached.gauges if gauge.reached] == ["equivalent_cost"]
    assert str(equivalent_reached).endswith("Raise the limit to continue: /budget equivalent_cost N")

    actual_reached = usage_budget_exceeded_error(
        tracker, SessionBudget(cost_usd=api_price, equivalent_cost_usd=total_equivalent * 2)
    )
    assert actual_reached is not None
    assert [gauge.key for gauge in actual_reached.gauges if gauge.reached] == ["cost"]
    assert str(actual_reached).endswith("Raise the limit to continue: /budget cost N")

    assert usage_budget_exceeded_error(tracker, SessionBudget(cost_usd=api_price * 2)) is None


def test_equivalent_cost_gauge_shows_with_subscription_usage_or_a_limit() -> None:
    mixed, subscription_price, api_price = _mixed_session()
    api_only = UsageTracker()
    api_only.record(model_entry(_API_MODEL), "agent", RunUsage(input_tokens=1_000, output_tokens=100, requests=1))

    [unlimited] = usage_budget_gauges(mixed, SessionBudget())
    assert (unlimited.key, unlimited.limit_value, unlimited.reached) == ("equivalent_cost", None, False)
    assert unlimited.current_amount == float(api_price + subscription_price)
    assert usage_budget_gauges(api_only, SessionBudget()) == []
    assert [gauge.key for gauge in usage_budget_gauges(api_only, SessionBudget(equivalent_cost_usd=Decimal(5)))] == [
        "equivalent_cost"
    ]
    assert [gauge.key for gauge in usage_budget_gauges(api_only, SessionBudget(cost_usd=Decimal(5)))] == ["cost"]

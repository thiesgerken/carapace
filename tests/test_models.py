"""Tests for pydantic models (no LLM tokens needed)."""

import json
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import httpx2
import pytest
from pydantic import ValidationError
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openai_codex import OpenAICodexProvider
from pydantic_ai.providers.openrouter import OpenRouterProvider

from carapace.llm import (
    make_model_factory,
    model_settings_for_config,
    model_settings_for_entry,
    normalize_provider_prefix,
)
from carapace.model_catalog import CatalogModel
from carapace.models.automations import AutomationCronTrigger, AutomationDefinition, AutomationsFile
from carapace.models.config import (
    AgentConfig,
    AvailableModelEntry,
    Config,
    ModelConnection,
    SandboxConfig,
    Secret,
    agent_available_model_entries,
)
from carapace.models.session import SessionBudget, SessionState
from carapace.models.user import UserConfig
from carapace.notifications.models import (
    NotificationsConfig,
    NotificationSubscription,
)
from carapace.security.context import (
    AuditEntry,
    SentinelVerdict,
    ToolCallEntry,
    UserMessageEntry,
)
from tests.model_entries import agent_config, model_entry


def test_config_defaults():
    cfg = Config()
    assert cfg.carapace.log_level == "info"
    assert cfg.agent.model == "anthropic:claude-sonnet-4-6"
    assert cfg.agent.default_session_budget == SessionBudget(autonomous_tool_calls=100)
    assert cfg.agent.sentinel_timeout_seconds == 600
    assert cfg.agent.tool_output_max_chars == 16_000
    assert cfg.notifications.enabled is True
    assert cfg.notifications.presence_ttl_seconds == 60
    assert cfg.sandbox.instance == "default"
    assert cfg.sandbox.network_name == "carapace-sandbox-default"
    assert cfg.sandbox.server_host is None
    assert (cfg.server.host, cfg.server.sandbox_host) == ("127.0.0.1", "127.0.0.1")
    ids = {e.model_id for e in cfg.agent.available_models}
    assert ids == {"anthropic:claude-sonnet-4-6", "anthropic:claude-haiku-5-5"}


@pytest.mark.parametrize("instance", ["", "-dev", "dev-", "dev wt", "dev/wt", "x" * 64])
def test_sandbox_instance_must_be_a_valid_label_value(instance: str) -> None:
    with pytest.raises(ValidationError):
        SandboxConfig(instance=instance)


def test_sandbox_instance_names_the_docker_network() -> None:
    assert SandboxConfig(instance="dev-wt-carapace_x.1").network_name == "carapace-sandbox-dev-wt-carapace_x.1"


def test_notification_subscription_rejects_non_normalized_user() -> None:
    with pytest.raises(ValidationError, match="username must not contain leading or trailing whitespace"):
        NotificationSubscription.model_validate(
            {
                "id": "sub-1",
                "user": " Thies ",
                "endpoint": "https://push.example.test/sub-1",
                "p256dh": "key",
                "auth": "auth",
                "subscribed_at": "2026-05-12T00:00:00Z",
                "expires_at": "2026-06-12T00:00:00Z",
            }
        )


def test_notifications_config_allows_missing_vapid_fields() -> None:
    config = NotificationsConfig.model_validate({})

    assert config.vapid_private_key is None
    assert config.vapid_subject is None


def test_automation_cron_trigger_accepts_valid_expression_and_timezone() -> None:
    trigger = AutomationCronTrigger.model_validate({"expression": "0 9 * * *", "timezone": "Europe/Berlin"})
    assert trigger.expression == "0 9 * * *"
    assert trigger.timezone == "Europe/Berlin"


def test_automation_cron_trigger_rejects_empty_expression() -> None:
    with pytest.raises(ValidationError, match="must not be empty"):
        AutomationCronTrigger.model_validate({"expression": "   "})


def test_automation_cron_trigger_rejects_invalid_expression() -> None:
    with pytest.raises(ValidationError, match="invalid cron expression"):
        AutomationCronTrigger.model_validate({"expression": "not-a-cron"})


def test_automation_cron_trigger_rejects_invalid_timezone() -> None:
    with pytest.raises(ValidationError, match="IANA time zone"):
        AutomationCronTrigger.model_validate({"expression": "0 9 * * *", "timezone": "Mars/Phobos"})


def test_automation_definition_rejects_persistent_session_for_unattended_automation() -> None:
    with pytest.raises(ValidationError, match="unattended must be false"):
        AutomationDefinition.model_validate(
            {
                "id": "morning-briefing",
                "user": "thies",
                "name": "Morning Briefing",
                "prompt": "Summarize the day.",
                "unattended": True,
                "persistent_session_id": "2026-05-09-10-00-deadbeef",
            }
        )


def test_automation_definition_accepts_attended_persistent_session() -> None:
    automation = AutomationDefinition.model_validate(
        {
            "id": "team-planning",
            "user": "thies",
            "name": "Team Planning",
            "prompt": "Continue planning.",
            "unattended": False,
            "persistent_session_id": "2026-05-09-10-00-deadbeef",
        }
    )
    assert automation.persistent_session_id == "2026-05-09-10-00-deadbeef"


def test_automation_definition_rejects_model_overrides_for_persistent_session() -> None:
    with pytest.raises(ValidationError, match="model overrides cannot be used"):
        AutomationDefinition.model_validate(
            {
                "id": "team-planning",
                "user": "thies",
                "name": "Team Planning",
                "prompt": "Continue planning.",
                "unattended": False,
                "persistent_session_id": "2026-05-09-10-00-deadbeef",
                "agent_model_name": "openai:gpt-5.4",
            }
        )


def test_automation_definition_rejects_session_mode_overrides_for_persistent_session() -> None:
    with pytest.raises(ValidationError, match="session mode overrides cannot be used"):
        AutomationDefinition.model_validate(
            {
                "id": "team-planning",
                "user": "thies",
                "name": "Team Planning",
                "prompt": "Continue planning.",
                "unattended": False,
                "persistent_session_id": "2026-05-09-10-00-deadbeef",
                "ask_mode": True,
            }
        )


def test_automation_definition_rejects_conflicting_session_modes() -> None:
    with pytest.raises(ValidationError, match="ask_mode and yolo_mode are mutually exclusive"):
        AutomationDefinition.model_validate(
            {
                "id": "daily-briefing",
                "user": "thies",
                "name": "Daily Briefing",
                "prompt": "Summarize the day.",
                "ask_mode": True,
                "yolo_mode": True,
            }
        )


def test_automation_definition_normalizes_optional_model_overrides() -> None:
    automation = AutomationDefinition.model_validate(
        {
            "id": "daily-briefing",
            "name": "Daily Briefing",
            "prompt": "Summarize the day.",
            "agent_model_name": "  openai:gpt-5.4  ",
            "sentinel_model_name": "   ",
            "title_model_name": " openai:gpt-5.4-mini ",
            "user": "thies",
        }
    )

    assert automation.agent_model_name == "openai:gpt-5.4"
    assert automation.sentinel_model_name is None
    assert automation.title_model_name == "openai:gpt-5.4-mini"


def test_automations_file_rejects_duplicate_automation_ids() -> None:
    with pytest.raises(ValidationError, match="duplicate automation id"):
        AutomationsFile.model_validate(
            {
                "automations": [
                    {"id": "daily", "user": "thies", "name": "Daily", "prompt": "First."},
                    {"id": "daily", "user": "thies", "name": "Daily Again", "prompt": "Second."},
                ]
            }
        )


def test_session_budget_zero_values_normalize_to_unlimited() -> None:
    budget = SessionBudget.model_validate(
        {"input_tokens": 0, "output_tokens": 0, "cost_usd": "0", "tool_calls": 0},
    )
    assert budget.input_tokens is None
    assert budget.output_tokens is None
    assert budget.cost_usd is None
    assert budget.tool_calls is None
    assert budget.has_any_limit is False


def test_session_budget_accepts_decimal_cost() -> None:
    budget = SessionBudget(cost_usd=Decimal("1.25"))
    assert budget.cost_usd == Decimal("1.25")


def test_session_budget_accepts_tool_call_limit() -> None:
    budget = SessionBudget(tool_calls=7)
    assert budget.tool_calls == 7
    assert budget.has_any_limit is True


def test_user_config_types_default_models_and_budget() -> None:
    config = UserConfig.model_validate(
        {
            "default_models": {"agent": " anthropic:test ", "sentinel": "", "title": None},
            "budgets": {"cost_usd": "1.25", "tool_calls": 5},
        }
    )

    assert config.default_models.agent == "anthropic:test"
    assert config.default_models.sentinel is None
    assert config.default_models.title is None
    assert config.budgets.cost_usd == Decimal("1.25")
    assert config.budgets.tool_calls == 5


def test_available_model_entry_shorthand_string():
    e = AvailableModelEntry.model_validate("anthropic:claude-haiku-4-5")
    assert e.provider == "anthropic"
    assert e.name == "claude-haiku-4-5"
    assert e.model_id == "anthropic:claude-haiku-4-5"
    assert e.max_input_tokens is None


def test_available_model_entry_mapping_with_max_input():
    e = model_entry("anthropic:claude-opus-4-6", max_input_tokens=200_000)
    assert e.model_id == "anthropic:claude-opus-4-6"
    assert e.max_input_tokens == 200_000


@pytest.mark.parametrize(
    ("data", "threshold"),
    [
        ({}, 120_000),  # 60 % of the assumed 200k window
        ({"max_input_tokens": 128_000}, 76_800),
        ({"max_input_tokens": 1_000_000}, 250_000),
        ({"max_input_tokens": 1_000_000, "compaction_threshold_tokens": 400_000}, 400_000),
    ],
)
def test_available_model_entry_compaction_threshold(data, threshold):
    e = model_entry("anthropic:m", **data)
    assert e.compaction_threshold == threshold


def test_unset_fields_of_a_model_follow_the_provider():
    listed = CatalogModel(name="m", context_window=100_000, vision=True)
    unknown = CatalogModel(name="m")

    def applied(catalog: CatalogModel | None, **own: Any) -> tuple[int | None, int, int, bool]:
        e = model_entry("anthropic:m", catalog=catalog, **own)
        return e.input_limit, e.context_window, e.compaction_threshold, e.accepts_images

    assert applied(None) == applied(unknown) == (None, 200_000, 120_000, False)
    assert applied(listed) == (100_000, 100_000, 60_000, True)
    assert applied(listed, max_input_tokens=50_000, vision=False) == (50_000, 50_000, 30_000, False)
    # The provider shrank the window below the stored threshold.
    assert applied(listed, compaction_threshold_tokens=150_000) == (100_000, 100_000, 60_000, True)
    assert model_entry("anthropic:m", catalog=listed).with_applied_values().max_input_tokens == 100_000


def test_available_model_entry_rejects_string_without_colon():
    with pytest.raises(ValidationError):
        AvailableModelEntry.model_validate("no-colon-model-id")


def test_available_model_entry_explicit_id():
    e = model_entry("openai:gpt-4o", id="corp:gpt-4o", max_input_tokens=128_000)
    assert e.model_id == "corp:gpt-4o"
    dumped = e.model_dump(mode="json")
    assert dumped["id"] == "corp:gpt-4o"


def test_model_dumps_leave_out_the_endpoint_and_the_key():
    e = model_entry("openai-chat:llama", api_key=Secret(raw="secret"), base_url="http://localhost:8000/v1")

    assert e.model_dump(mode="json").keys().isdisjoint({"connection", "api_key", "base_url"})
    assert "secret" not in e.model_dump_json() + e.connection.model_dump_json() + repr(e)
    assert e.model_dump()["provider"] == "openai-chat"


_URL = "http://localhost:8000/v1"


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"type": "litellm", "api": "chat"}, "requires base_url"),
        ({"type": "openai-compatible", "base_url": _URL}, "requires api"),
        ({"type": "anthropic", "base_url": _URL}, "does not take base_url"),
        ({"type": "openai", "api": "chat", "base_url": _URL}, "does not take base_url"),
        ({"type": "google", "api": "chat"}, "does not take api"),
        ({"type": "chatgpt", "api_key": "secret"}, "does not take api_key"),
        ({"type": "other"}, "requires other_provider"),
        ({"type": "other", "other_provider": "groq", "api_key": "secret"}, "does not take api_key"),
        ({"type": "anthropic", "prefix": "a:b"}, "must not contain a colon"),
    ],
)
def test_a_connection_has_exactly_the_fields_of_its_type(fields: dict[str, Any], problem: str):
    with pytest.raises(ValidationError, match=problem):
        ModelConnection.model_validate({"prefix": "x", "name": "X"} | fields)


@pytest.mark.parametrize(
    "provider",
    [
        "anthropic",
        "google-gla",
        "google-vertex",
        "openrouter",
        "openai-codex",
        "openai-chat",
        "openai-responses",
        "groq",
    ],
)
def test_a_connection_from_the_environment_keeps_its_provider(provider: str):
    connection = ModelConnection.from_environment(provider)
    assert (connection.provider, connection.prefix, connection.api_key) == (provider, provider, None)


def test_available_model_entry_rejects_thinking_budget_tokens_for_non_openai_provider():
    with pytest.raises(ValidationError):
        model_entry("anthropic:claude-opus-4-6", thinking_budget_tokens=2048)


def test_agent_config_rejects_models_and_prefixes_without_a_connection_of_their_own():
    anthropic = ModelConnection.from_environment("anthropic")
    other_key = anthropic.model_copy(update={"api_key": Secret(raw="other")})
    entry = model_entry("anthropic:claude-haiku-4-5")
    for connections, problem in (
        ([], "is not in the model catalog"),
        ([other_key], "is not in the model catalog"),
        ([anthropic, other_key], "the same prefix"),
    ):
        with pytest.raises(ValidationError, match=problem):
            AgentConfig.model_validate(dict(agent_config(entry)) | {"connections": connections})


def test_agent_config_requires_model_sentinel_title_in_available_list():
    with pytest.raises(ValidationError):
        AgentConfig.model_validate({"available_models": []})


def test_agent_available_model_entries_last_duplicate_id_wins():
    first = model_entry("openai-chat:gpt-4o", id="local:gpt-4o", max_input_tokens=1)
    last = first.model_copy(update={"max_input_tokens": 2})

    rows = agent_available_model_entries(agent_config(first, model_entry("anthropic:a"), last))

    assert [e.model_id for e in rows] == ["anthropic:a", "local:gpt-4o"]
    assert rows[1].max_input_tokens == 2


def _no_codex_provider(user: str) -> OpenAICodexProvider:
    raise AssertionError(f"unexpected Codex provider lookup for {user!r}")


def test_make_model_factory_openai_compatible_row():
    cfg = Config(
        agent=agent_config(
            model_entry("anthropic:claude-sonnet-4-6"),
            model_entry("openai-chat:custom", id="on-prem:custom", base_url="http://llm/v1", api_key=Secret(raw="x")),
        )
    )
    factory = make_model_factory(cfg, _no_codex_provider)
    m = factory("on-prem:custom", user="thies")
    assert isinstance(m, OpenAIChatModel)


def test_make_model_factory_openai_responses_row_forces_responses_api():
    cfg = Config(
        agent=agent_config(
            model_entry("anthropic:claude-sonnet-4-6"),
            model_entry(
                "openai-responses:custom", id="on-prem:custom", base_url="http://llm/v1", api_key=Secret(raw="x")
            ),
        )
    )
    factory = make_model_factory(cfg, _no_codex_provider)
    m = factory("on-prem:custom", user="thies")
    assert isinstance(m, OpenAIResponsesModel)


def test_make_model_factory_openrouter_row():
    cfg = Config(agent=agent_config(model_entry("openrouter:anthropic/claude-sonnet-4.5", api_key=Secret(raw="x"))))
    factory = make_model_factory(cfg, _no_codex_provider)
    m = factory("openrouter:anthropic/claude-sonnet-4.5", user="thies")
    assert isinstance(m, OpenRouterModel)
    assert isinstance(m.provider, OpenRouterProvider)


@pytest.mark.parametrize(
    "model_id",
    [
        "anthropic:claude-haiku-4-5",
        "google-gla:gemini-3.5-flash",
        "google-vertex:gemini-3.5-flash",
        "openrouter:openai/gpt-5.2",
        "openai-responses:gpt-5.2",
    ],
)
def test_a_connection_uses_its_own_key_instead_of_the_environments(monkeypatch: pytest.MonkeyPatch, model_id: str):
    for name in ("ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(name, "from-the-environment")
    # Vertex prefers these over a key from the environment.
    for name in ("GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION"):
        monkeypatch.delenv(name, raising=False)

    def used_key(api_key: Secret | None) -> str:
        cfg = Config(agent=agent_config(model_entry(model_id, api_key=api_key)))
        client = make_model_factory(cfg, _no_codex_provider)(model_id, user="thies").client
        return client.api_key if hasattr(client, "api_key") else client._api_client.api_key

    assert used_key(Secret(raw="its-own")) == "its-own"
    assert used_key(None) == "from-the-environment"


@pytest.mark.parametrize("provider", ["openai-chat", "openai-responses"])
async def test_the_openai_key_from_the_environment_never_reaches_another_host(
    monkeypatch: pytest.MonkeyPatch, provider: str
):
    monkeypatch.setenv("OPENAI_API_KEY", "from-the-environment")
    requests: list[httpx2.Request] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(401)

    monkeypatch.setattr(
        "carapace.llm.retry_http_client", lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    )
    cfg = Config(agent=agent_config(model_entry(f"{provider}:custom", base_url="https://llm.example.com/v1")))
    model = make_model_factory(cfg, _no_codex_provider)(f"{provider}:custom", user="thies")

    with pytest.raises(ModelHTTPError):
        await Agent(model).run("hi")

    assert [request.url.host for request in requests] == ["llm.example.com"]
    assert not any("from-the-environment" in value for value in requests[0].headers.values())


def test_make_model_factory_rejects_unregistered_model():
    cfg = Config()
    factory = make_model_factory(cfg, _no_codex_provider)
    with pytest.raises(ValueError, match="not registered"):
        factory("openai:gpt-4o", user="thies")


def test_model_settings_for_config_enables_openrouter_usage_accounting():
    cfg = Config(agent=agent_config(model_entry("openrouter:openai/gpt-5.2")))

    settings = model_settings_for_config(cfg, "openrouter:openai/gpt-5.2")

    assert settings == {"openrouter_usage": {"include": True}}


def test_make_model_factory_resolves_registered_alias(monkeypatch: pytest.MonkeyPatch):
    cfg = Config(agent=agent_config(model_entry("anthropic:claude-opus-4-6", id="alias:opus")))
    seen: list[str] = []

    def _fake_infer(model_name: str, **_credentials: object) -> MagicMock:
        seen.append(model_name)
        return MagicMock()

    monkeypatch.setattr("carapace.llm.infer_model_with_retry_transport", _fake_infer)
    factory = make_model_factory(cfg, _no_codex_provider)
    _ = factory("alias:opus", user="thies")
    assert seen == ["anthropic:claude-opus-4-6"]


def test_model_settings_for_config_uses_thinking_and_budget():
    cfg = Config(
        agent=agent_config(
            model_entry(
                "openai-chat:qwen/qwen3-32b",
                id="local:qwen",
                base_url="http://llm/v1",
                thinking="low",
                thinking_budget_tokens=2048,
            )
        )
    )

    settings = model_settings_for_config(cfg, "local:qwen", default_thinking=True)

    assert settings == {
        "openai_reasoning_effort": "low",
        "extra_body": {"thinking_budget_tokens": 2048},
    }


@pytest.mark.parametrize("provider", ["openai-chat", "openai-responses"])
@pytest.mark.parametrize(
    ("name", "thinking", "catalog", "effort"),
    [
        # What an admin chose is always sent.
        ("gemini/gemini-3.5-flash", "low", None, "low"),
        ("gemini/gemini-3.5-flash", False, None, "none"),
        ("gemini/gemini-3.5-flash", True, None, "medium"),
        ("openai/gpt-5.5", "xhigh", None, "xhigh"),
        ("qwen3-27b", False, CatalogModel(name="listed", thinking=False), "none"),
        # The default of the role is not, even if the provider says that the model can think.
        ("gemini/gemini-3.5-flash", None, None, None),
        ("claude-sonnet-4-6", None, CatalogModel(name="listed", thinking=True), None),
        # OpenAI's own models get both.
        ("gpt-5.5", None, None, "medium"),
        ("gpt-5.5", False, None, "none"),
    ],
)
async def test_the_thinking_setting_reaches_the_server_whatever_the_models_name(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    name: str,
    thinking: bool | str | None,
    catalog: CatalogModel | None,
    effort: str | None,
):
    bodies: list[dict[str, Any]] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(401)

    monkeypatch.setattr(
        "carapace.llm.retry_http_client", lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    )
    entry = model_entry(f"{provider}:{name}", base_url="https://llm.example.com/v1", thinking=thinking, catalog=catalog)
    model = make_model_factory(Config(agent=agent_config(entry)), _no_codex_provider)(entry.model_id, user="thies")

    with pytest.raises(ModelHTTPError):
        await Agent(model).run("hi", model_settings=model_settings_for_entry(entry, default_thinking=True))

    sent = (
        bodies[0].get("reasoning_effort") if provider == "openai-chat" else bodies[0].get("reasoning", {}).get("effort")
    )
    assert sent == effort


@pytest.mark.parametrize("provider", ["openai-chat", "openai-responses"])
def test_openais_own_api_leaves_the_thinking_setting_to_pydantic_ai(provider: str):
    # OpenAI rejects an effort, even "none", for a model that can't reason.
    entry = model_entry(f"{provider}:gpt-4o", thinking=False)

    assert model_settings_for_entry(entry, default_thinking=True) == {"thinking": False}


def test_model_settings_for_config_sets_max_tokens_for_anthropic_thinking():
    # Budget-based Anthropic thinking (haiku has no adaptive thinking) maps True -> 10000
    # budget; without a raised max_tokens, Anthropic rejects the request because
    # pydantic_ai defaults max_tokens to 4096 (<= budget).
    cfg = Config(agent=agent_config(model_entry("anthropic:claude-haiku-4-5")))

    settings = model_settings_for_config(cfg, "anthropic:claude-haiku-4-5", default_thinking=True)

    assert settings == {"thinking": True, "max_tokens": 10000 + 8192}


def test_model_settings_for_config_no_max_tokens_for_non_anthropic_thinking():
    cfg = Config(
        agent=agent_config(model_entry("openai-chat:qwen/qwen3-32b", id="local:qwen", base_url="http://llm/v1"))
    )

    settings = model_settings_for_config(cfg, "local:qwen", default_thinking=True)

    assert "max_tokens" not in (settings or {})


def test_session_state_defaults():
    state = SessionState.now(origin="user", session_id="abc123")
    assert (state.origin, state.owner) == ("user", None)
    assert state.attributes.private is False
    assert state.knowledge_last_committed_at is None


def test_sentinel_verdict():
    v = SentinelVerdict(decision="allow", explanation="safe operation", risk_level="low")
    assert v.decision == "allow"
    assert v.risk_level == "low"


def test_tool_call_entry():
    entry = ToolCallEntry(tool="exec", args={"command": "ls"}, decision="auto_allowed")
    assert entry.type == "tool_call"
    assert entry.tool == "exec"


def test_user_message_entry():
    entry = UserMessageEntry(content="hello")
    assert entry.type == "user_message"
    assert entry.content == "hello"


def test_audit_entry():
    entry = AuditEntry.now(kind="tool_call", tool="exec", final_decision="auto_allowed")
    assert entry.kind == "tool_call"
    assert entry.sentinel_verdict is None


def test_normalize_provider_prefix():
    # Legacy v1 google prefixes rewrite to their v2 names.
    assert normalize_provider_prefix("google-gla:gemini-2.0-flash") == "google:gemini-2.0-flash"
    assert normalize_provider_prefix("google-vertex:gemini-2.0-flash") == "google-cloud:gemini-2.0-flash"
    # Everything else (including current names and colons in the model name) is untouched.
    assert normalize_provider_prefix("anthropic:claude-opus-4-8") == "anthropic:claude-opus-4-8"
    assert normalize_provider_prefix("google:gemini-2.0-flash") == "google:gemini-2.0-flash"
    assert normalize_provider_prefix("openai:gpt-4o") == "openai:gpt-4o"


def test_model_construction_without_provider_key(monkeypatch):
    # A fresh install has no credentials yet; construction must still succeed so the admin can
    # boot the server and configure the catalog (the auth failure lands on the first request).
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from carapace.llm import infer_model_with_retry_transport

    model = infer_model_with_retry_transport("anthropic:claude-sonnet-4-6")
    assert model.model_name == "claude-sonnet-4-6"

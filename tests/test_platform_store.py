from __future__ import annotations

import pytest
from pydantic import ValidationError

from carapace.models.config import (
    AgentConfig,
    AvailableModelEntry,
    Config,
    ModelConnection,
    Secret,
    SessionCommitConfig,
    SessionsConfig,
)
from carapace.platform_store import PlatformSettingsStore
from tests.model_entries import agent_config, model_entry


def _agent(**overrides) -> AgentConfig:
    base = dict(
        model="anthropic:claude-sonnet-4-6",
        sentinel_model="anthropic:claude-haiku-4-5",
        title_model="anthropic:claude-haiku-4-5",
        available_models=[
            AvailableModelEntry.model_validate("anthropic:claude-sonnet-4-6"),
            AvailableModelEntry.model_validate("anthropic:claude-haiku-4-5"),
        ],
    )
    base.update(overrides)
    return AgentConfig(**base)


def test_overlay_empty_db_falls_back_to_code_defaults(db_factory):
    # No seeding on a fresh DB: overlay must fall back to the AgentConfig code defaults
    # (sonnet + haiku) and validate, so the server still boots until an admin saves a catalog.
    store = PlatformSettingsStore(db_factory)
    assert store.load_catalog() == ([], [])

    overlaid = store.overlay_config(Config(agent=_agent()))
    assert {m.model_id for m in overlaid.agent.available_models} == {
        "anthropic:claude-sonnet-4-6",
        "anthropic:claude-haiku-4-5",
    }


def test_the_catalog_round_trips_with_its_connections(db_factory):
    store = PlatformSettingsStore(db_factory)
    entries = [
        model_entry("openai:gpt-x", api_key=Secret(raw="sk-raw"), thinking=False, enabled=False),
        model_entry("openai-chat:local", base_url="http://x", api_key=Secret(env="OPENAI_KEY"), vision=True),
        model_entry("openrouter:r1", api_key=Secret(file="/run/secrets/key"), id="no-prefix"),
        model_entry("groq:llama"),
    ]
    empty = ModelConnection.from_environment("anthropic")
    agent = agent_config(*entries, model="openai-chat:local", sentinel_model="groq:llama", title_model="groq:llama")
    store.save_agent_config(agent.model_copy(update={"connections": [*agent.connections, empty]}))

    connections, models = store.load_catalog()
    assert {m.model_id: m for m in models} == {e.model_id: e.model_copy(update={"id": e.model_id}) for e in entries}
    assert sorted(c.prefix for c in connections) == ["anthropic", "groq", "openai", "openai-chat", "openrouter"]


def test_saving_the_agent_config_replaces_the_whole_catalog(db_factory):
    store = PlatformSettingsStore(db_factory)
    store.save_agent_config(agent_config(model_entry("anthropic:a")))
    store.save_agent_config(agent_config(model_entry("openrouter:b")))
    connections, models = store.load_catalog()
    assert [c.prefix for c in connections] == ["openrouter"]
    assert [m.model_id for m in models] == ["openrouter:b"]


def test_duplicate_model_ids_are_deduplicated(db_factory):
    # Same id listed twice was valid before (last wins); must not PK-conflict on seed/save.
    store = PlatformSettingsStore(db_factory)
    agent = agent_config(
        model_entry("x:y", id="dup", max_input_tokens=1), model_entry("x:y", id="dup", max_input_tokens=2)
    )

    store.save_agent_config(agent)  # dedup on save must not PK-conflict
    _, loaded = store.load_catalog()
    assert len(loaded) == 1
    assert loaded[0].max_input_tokens == 2  # last entry wins


def test_assemble_agent_config_validates_defaults_in_catalog(db_factory):
    store = PlatformSettingsStore(db_factory)
    # Catalog lacks the configured default model -> AgentConfig validation must reject.
    store.save_agent_config(agent_config(model_entry("anthropic:claude-haiku-4-5")))
    store.save_section("agent", {"model": "anthropic:missing"})

    with pytest.raises(ValidationError):
        store.assemble_agent_config(_agent())


def test_save_agent_config_persists_models_and_scalars(db_factory):
    store = PlatformSettingsStore(db_factory)
    agent = _agent(max_parallel_llm=7, model="anthropic:claude-haiku-4-5")
    store.save_agent_config(agent)

    assembled = store.assemble_agent_config(_agent())
    assert assembled.max_parallel_llm == 7
    assert assembled.model == "anthropic:claude-haiku-4-5"
    assert {m.model_id for m in assembled.available_models} == {
        "anthropic:claude-sonnet-4-6",
        "anthropic:claude-haiku-4-5",
    }


def test_overlay_config_replaces_agent_and_sessions_only(db_factory):
    store = PlatformSettingsStore(db_factory)
    config = Config(
        agent=_agent(),
        sessions=SessionsConfig(commit=SessionCommitConfig(path_prefix="sessions")),
    )
    store.save_agent_config(_agent(max_parallel_llm=9))
    store.save_section("sessions", {"commit": {"path_prefix": "archived"}})

    overlaid = store.overlay_config(config)
    assert overlaid.agent.max_parallel_llm == 9
    assert overlaid.sessions.commit.path_prefix == "archived"
    # Operator sections untouched.
    assert overlaid.database == config.database
    assert overlaid.server == config.server


def test_assemble_sessions_falls_back_to_file_when_unset(db_factory):
    store = PlatformSettingsStore(db_factory)
    file_sessions = SessionsConfig(commit=SessionCommitConfig(path_prefix="custom"))
    assert store.assemble_sessions_config(file_sessions) == file_sessions

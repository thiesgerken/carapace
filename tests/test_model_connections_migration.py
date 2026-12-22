from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import JSON, Column, MetaData, Table, select
from sqlalchemy.orm import sessionmaker

from carapace.database.engine import _alembic_config, create_engine_and_factory, migration_connection
from carapace.models.config import DatabaseConfig
from carapace.platform_store import PlatformSettingsStore

_PROXY = {"base_url": "https://llm.example.com/v1", "api_key": {"raw": "one"}}


def _model(model_id: str, provider: str, name: str, **data: Any) -> dict[str, Any]:
    fields = {"provider": provider, "name": name} | data
    # An entry with the default ID is stored without one.
    if model_id != f"{provider}:{name}":
        fields["id"] = model_id
    return {"id": model_id, "provider": provider, "name": name, "data": fields}


def _migrate(tmp_path: Path, models: list[dict[str, Any]]) -> tuple[dict, dict, dict]:
    """The connections and models after the upgrade, and the stored models after going back."""
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(engine.url.render_as_string(hide_password=False))
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0036")
        before = Table("models", MetaData(), Column("data", JSON), autoload_with=conn)
        if models:
            conn.execute(before.insert(), models)

        # All the way, because the store reads the tables as they are today.
        command.upgrade(cfg, "head")
        connections, entries = PlatformSettingsStore(sessionmaker(conn)).load_catalog()

        command.downgrade(cfg, "0036")
        stored = {row.id: (row.provider, row.name, row.data) for row in conn.execute(select(before))}
    engine.dispose()
    return {c.prefix: c for c in connections}, {e.model_id: e for e in entries}, stored


def test_models_with_the_same_endpoint_and_key_share_a_connection_and_keep_ids_and_settings(tmp_path: Path) -> None:
    models = [
        _model("proxy:flash", "openai-chat", "gemini/gemini-3.5-flash", max_input_tokens=200_000, **_PROXY),
        # `openai` with an endpoint of its own used the same API as `openai-chat`.
        _model("proxy:pro", "openai", "gemini/gemini-3.5-pro", thinking=False, enabled=False, **_PROXY),
        _model("other:flash", "openai-chat", "flash", **(_PROXY | {"api_key": {"env": "OTHER_KEY"}})),
        _model("codex-only-id", "openai-codex", "gpt-5.5"),
        _model("anthropic:claude-haiku-4-5", "anthropic", "claude-haiku-4-5", vision=True),
    ]

    connections, entries, stored = _migrate(tmp_path, models)

    assert set(connections) == {"proxy", "other", "openai-codex", "anthropic"}
    proxy = connections["proxy"]
    assert (proxy.type, proxy.api) == ("openai-compatible", "chat")
    assert proxy.base_url == _PROXY["base_url"]
    assert proxy.api_key is not None and proxy.api_key.raw == "one"
    other = connections["other"]
    assert other.api_key is not None and other.api_key.env == "OTHER_KEY"
    # Two connections to one host are told apart by their prefix.
    assert (other.name, proxy.name) == ("llm.example.com", "llm.example.com (proxy)")
    assert (connections["openai-codex"].type, connections["openai-codex"].api_key) == ("chatgpt", None)

    assert set(entries) == {model["id"] for model in models}
    assert entries["proxy:flash"].connection == entries["proxy:pro"].connection == proxy
    assert (entries["proxy:flash"].name, entries["proxy:flash"].max_input_tokens) == (
        "gemini/gemini-3.5-flash",
        200_000,
    )
    assert (entries["proxy:pro"].thinking, entries["proxy:pro"].enabled) == (False, False)
    assert entries["codex-only-id"].name == "gpt-5.5"
    assert entries["anthropic:claude-haiku-4-5"].vision is True

    provider, name, data = stored["proxy:pro"]
    assert (provider, name) == ("openai-chat", "gemini/gemini-3.5-pro")
    assert data == models[1]["data"] | {"provider": "openai-chat"}


@pytest.mark.parametrize(
    ("provider", "endpoint", "expected"),
    [
        ("openai", {}, ("openai", "responses")),
        ("openai", {"api_key": {"raw": "k"}}, ("openai", "chat")),
        ("openai", {"base_url": "http://x"}, ("openai-compatible", "chat")),
        ("openai-chat", {}, ("openai", "chat")),
        ("openai-responses", {}, ("openai", "responses")),
        ("openai-responses", {"base_url": "http://x"}, ("openai-compatible", "responses")),
        ("google-gla", {}, ("google", None)),
        ("google-vertex", {}, ("google-vertex", None)),
        ("openrouter", {"api_key": {"file": "/run/secrets/key"}}, ("openrouter", None)),
        ("groq", {}, ("other", None)),
    ],
)
def test_every_provider_keeps_the_api_it_used(
    tmp_path: Path, provider: str, endpoint: dict[str, Any], expected: tuple[str, str | None]
) -> None:
    _, entries, stored = _migrate(tmp_path, [_model("x:m", provider, "m", **endpoint)])

    connection = entries["x:m"].connection
    assert (connection.type, connection.api) == expected
    assert connection.other_provider == ("groq" if provider == "groq" else None)
    _, _, data = stored["x:m"]
    assert {key: data[key] for key in data if key in ("base_url", "api_key")} == endpoint


@pytest.mark.parametrize(
    ("ids", "prefix"),
    [
        (["proxy:a", "proxy:b"], "proxy"),
        (["a", "b"], "llm-example-com-4000"),
        (["proxy:a", "b"], "llm-example-com-4000"),
        # The default IDs of the old provider: a proxy must not look like OpenAI.
        (["openai:a", "openai:b"], "llm-example-com-4000"),
        # The IDs are from before the models were switched to another OpenAI provider.
        (["openai-chat:a"], "llm-example-com-4000"),
    ],
)
def test_the_prefix_of_a_connection_with_an_endpoint(tmp_path: Path, ids: list[str], prefix: str) -> None:
    models = [
        _model(i, "openai", i.rpartition(":")[2], base_url="https://user:pw@llm.example.com:4000/v1") for i in ids
    ]
    # OpenAI itself gets its natural prefix, though its model sorts last.
    plain = _model("openai:z", "openai", "z")

    connections, entries, _ = _migrate(tmp_path, [*models, plain])

    assert set(connections) == {prefix, "openai"}
    assert connections[prefix].name == "llm.example.com:4000"
    assert connections["openai"].base_url is None
    assert entries["openai:z"].connection == connections["openai"]


def test_a_taken_prefix_gets_a_number(tmp_path: Path) -> None:
    keys = [{"raw": "one"}, {"raw": "two"}, {"raw": "three"}]
    models = [_model(f"or:{i}", "openrouter", f"m{i}", api_key=key) for i, key in enumerate(keys)]

    connections, _, _ = _migrate(tmp_path, models)

    assert sorted((c.prefix, c.name) for c in connections.values()) == [
        ("or", "OpenRouter"),
        ("or-2", "OpenRouter (or-2)"),
        ("or-3", "OpenRouter (or-3)"),
    ]


def test_an_empty_catalog_stays_empty(tmp_path: Path) -> None:
    assert _migrate(tmp_path, []) == ({}, {}, {})

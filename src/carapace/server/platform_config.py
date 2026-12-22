"""Putting a changed agent config into effect."""

from __future__ import annotations

from ..llm import ModelFactory, make_model_factory
from ..models.config import AgentConfig
from .state import server_module

server = server_module()


def store_agent_config(agent: AgentConfig, *, model_factory: ModelFactory | None = None) -> None:
    """Persist *agent* and use it from now on, also in active sessions."""
    config = server._config.model_copy(update={"agent": agent})
    if model_factory is None:
        model_factory = make_model_factory(config, server._codex_accounts.provider_for)
    # Defaults and catalog are stored together even though only one of them changed: with one of them missing in
    # the database, a release with other built-in values could no longer start on the stored half.
    server._platform_store.save_agent_config(agent)
    server.__dict__["_config"] = config
    server.__dict__["_model_factory"] = model_factory
    server._engine.apply_platform_model_config(config, model_factory=model_factory)

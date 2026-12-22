"""Model catalog and per-session model override helpers."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from contextlib import suppress
from typing import Any, Literal, Protocol

from loguru import logger
from pydantic_ai.models import Model, infer_model
from pydantic_ai.settings import ModelSettings

from ..llm import DisabledModelError, ModelFactory, model_settings_for_entry, resolve_available_model_entry
from ..models.config import (
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    AvailableModelEntry,
    Config,
    agent_available_model_entries,
    default_compaction_threshold,
)
from ..models.session import SessionState
from .manager import SessionManager
from .types import ActiveSession

ModelType = Literal["agent", "sentinel", "title", "compaction"]


class SessionModelHost(Protocol):
    _active: dict[str, ActiveSession]
    _config: Config
    _session_mgr: SessionManager
    _model_factory: ModelFactory | None

    async def _generate_title(self, active: ActiveSession, events: list[dict[str, Any]]) -> str: ...


def _logger() -> Any:
    engine_module = sys.modules.get("carapace.session.engine")
    if engine_module is None:
        return logger
    return getattr(engine_module, "logger", logger)


class SessionModelMixin(SessionModelHost):
    def _compaction_model_default(self) -> str:
        """Resolved platform default for the compaction model (falls back to the title model)."""
        return self._config.agent.compaction_model or self._config.agent.title_model

    @property
    def available_models(self) -> list[str]:
        return [e.model_id for e in self.available_model_entries]

    @property
    def available_model_entries(self) -> list[AvailableModelEntry]:
        """Deduplicated ``agent.available_models`` (last row per ``model_id``), sorted by id."""
        return agent_available_model_entries(self._config.agent)

    @property
    def enabled_model_entries(self) -> list[AvailableModelEntry]:
        """Catalog rows that can be used. Disabled rows stay in ``available_model_entries``
        so lookups (context window, vision) keep working for sessions that still reference them."""
        return [e for e in self.available_model_entries if e.usable]

    @property
    def offered_model_entries(self) -> list[AvailableModelEntry]:
        """The models to choose from. One that is gone still works, so whoever has it selected can keep it."""
        return [e for e in self.enabled_model_entries if not e.gone]

    def _model_entry(self, model_id: str) -> AvailableModelEntry | None:
        return next((e for e in self.available_model_entries if e.model_id == model_id), None)

    def _max_input_tokens_for_model_id(self, model_id: str) -> int | None:
        entry = self._model_entry(model_id)
        return entry.input_limit if entry is not None else None

    def compaction_threshold_for_model_id(self, model_id: str) -> int:
        entry = self._model_entry(model_id)
        return (
            entry.compaction_threshold
            if entry is not None
            else default_compaction_threshold(DEFAULT_CONTEXT_WINDOW_TOKENS)
        )

    def assert_models_enabled(self, active: ActiveSession) -> None:
        """Turn-level gate for the session's model overrides.

        Only the agent model is resolved per turn, so sentinel/title/compaction overrides would
        otherwise keep running on a stale model object after their catalog row was switched off.
        Platform defaults need no check — ``AgentConfig`` refuses to point them at a disabled row.
        """
        entries = {e.model_id: e for e in self.available_model_entries}
        overrides: dict[ModelType, str | None] = {
            "agent": active.agent_model_name,
            "sentinel": active.sentinel_model_name,
            "title": active.title_model_name,
            "compaction": active.compaction_model_name,
        }
        for model_type, name in overrides.items():
            entry = entries.get(name) if name is not None else None
            if entry is not None and not entry.usable:
                raise DisabledModelError(f"{model_type} model {name!r} is disabled — select another model")

    def _resolve_model(self, name: str, user: str) -> Model:
        """Create a Model from a name for *user*, using the model_factory if available."""
        return self._model_factory(name, user=user) if self._model_factory else infer_model(name)

    def _resolve_model_entry(self, name: str) -> AvailableModelEntry:
        """The enabled catalog row of a model that is about to be used."""
        return resolve_available_model_entry(self._config, name)

    def _resolve_model_settings(self, name: str) -> ModelSettings | None:
        """Build per-model request settings from the configured catalog."""
        return model_settings_for_entry(self._resolve_model_entry(name), default_thinking=True)

    def apply_platform_model_config(
        self,
        config: Config,
        *,
        model_factory: ModelFactory | None,
    ) -> None:
        self._config = config
        self._model_factory = model_factory
        for active in self._active.values():
            active.agent_model = None
            if active.sentinel is not None:
                model_name = active.sentinel_model_name or config.agent.sentinel_model
                try:
                    active.sentinel.set_model_runtime(
                        model=model_name,
                        model_factory=model_factory,
                        model_entry_resolver=self._resolve_model_entry,
                    )
                except Exception as exc:
                    if active.sentinel_model_name is None:
                        raise
                    _logger().warning(
                        f"Active sentinel model override {active.sentinel_model_name!r} for session "
                        + f"{active.state.session_id} is no longer valid after platform config update: {exc}. "
                        + f"Falling back to {config.agent.sentinel_model!r}."
                    )
                    active.sentinel.set_model_runtime(
                        model=config.agent.sentinel_model,
                        model_factory=model_factory,
                        model_entry_resolver=self._resolve_model_entry,
                    )
                    active.sentinel_model_name = None
                    active.state.sentinel_model_name = None
                    self._session_mgr.save_state(active.state)

    def reset_user_models(self, user: str) -> None:
        """Rebuild the cached models of *user*'s active sessions.

        Needed when the user's ChatGPT subscription login changes: cached models hold the provider
        of the previous login and would keep using its credentials.
        """
        for active in self._active.values():
            if active.owner != user:
                continue
            active.agent_model = None
            if active.sentinel is not None:
                # A session keeps the selection of a disabled model, and its next turn reports it.
                with suppress(DisabledModelError):
                    active.sentinel.set_model(active.sentinel_model_name or self._config.agent.sentinel_model)

    def _restore_persisted_model_overrides(self, active: ActiveSession) -> None:
        """Validate restored overrides, falling back to defaults when they are no longer usable.

        A disabled model is kept as the override: no silent fallback, the next request fails with
        the disabled-model error so the user sees why nothing runs.
        """
        state_changed = False

        if active.agent_model_name is not None:
            try:
                active.agent_model = self._resolve_model(active.agent_model_name, active.owner)
            except DisabledModelError:
                pass
            except Exception as exc:
                _logger().warning(
                    f"Persisted agent model override {active.agent_model_name!r} for session "
                    + f"{active.state.session_id} is no longer valid: {exc}. Falling back to "
                    + f"{self._config.agent.model!r}."
                )
                self._apply_model_override(active, "agent", None, None)
                state_changed = True

        if active.sentinel_model_name is not None and active.sentinel is not None:
            try:
                active.sentinel.set_model(active.sentinel_model_name)
            except DisabledModelError:
                pass
            except Exception as exc:
                _logger().warning(
                    f"Persisted sentinel model override {active.sentinel_model_name!r} for session "
                    + f"{active.state.session_id} is no longer valid: {exc}. Falling back to "
                    + f"{self._config.agent.sentinel_model!r}."
                )
                self._apply_model_override(active, "sentinel", None, None)
                state_changed = True

        if active.title_model_name is not None:
            try:
                self._resolve_model(active.title_model_name, active.owner)
            except DisabledModelError:
                pass
            except Exception as exc:
                _logger().warning(
                    f"Persisted title model override {active.title_model_name!r} for session "
                    + f"{active.state.session_id} is no longer valid: {exc}. Falling back to "
                    + f"{self._config.agent.title_model!r}."
                )
                self._apply_model_override(active, "title", None, None)
                state_changed = True

        if active.compaction_model_name is not None:
            try:
                self._resolve_model(active.compaction_model_name, active.owner)
            except DisabledModelError:
                pass
            except Exception as exc:
                _logger().warning(
                    f"Persisted compaction model override {active.compaction_model_name!r} for session "
                    + f"{active.state.session_id} is no longer valid: {exc}. Falling back to "
                    + f"{self._compaction_model_default()!r}."
                )
                self._apply_model_override(active, "compaction", None, None)
                state_changed = True

        if state_changed:
            self._session_mgr.save_state(active.state)

    def update_session_model_overrides(
        self, session_id: str, overrides: Mapping[ModelType, str | None]
    ) -> SessionState:
        """Set or (with ``None``) reset the session's model per role; all or none apply.

        Raises when a named model cannot be resolved for the session's owner.
        """
        active = self._active.get(session_id)
        state = active.state if active is not None else self._session_mgr.load_state(session_id)
        if state is None:
            raise KeyError(session_id)
        owner = active.owner if active is not None else self._session_mgr.load_meta(session_id).user
        resolved = {role: self._resolve_model(name, owner) for role, name in overrides.items() if name is not None}

        for role, name in overrides.items():
            if active is not None:
                self._apply_model_override(active, role, name, resolved.get(role) if role == "agent" else None)
            else:
                setattr(state, f"{role}_model_name", name)
        self._session_mgr.save_state(state)
        return state

    def _apply_model_override(
        self, active: ActiveSession, model_type: ModelType, name: str | None, model_obj: Model | None = None
    ) -> None:
        if model_type == "agent":
            active.agent_model = model_obj
            active.agent_model_name = name
            active.state.agent_model_name = name
        elif model_type == "sentinel":
            active.sentinel_model_name = name
            active.state.sentinel_model_name = name
            if active.sentinel:
                active.sentinel.set_model(name or self._config.agent.sentinel_model)
        elif model_type == "title":
            active.title_model_name = name
            active.state.title_model_name = name
        elif model_type == "compaction":
            active.compaction_model_name = name
            active.state.compaction_model_name = name

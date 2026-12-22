"""Model catalog and per-session model override helpers."""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from typing import Any, Protocol, get_args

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
from ..models.session import ModelType, SessionState
from ..models.user import UserConfig
from ..user_defaults import session_default_model
from .manager import SessionManager
from .types import ActiveSession


class SessionModelHost(Protocol):
    _active: dict[str, ActiveSession]
    _config: Config
    _session_mgr: SessionManager
    _model_factory: ModelFactory | None
    _user_config_for: Callable[[str], UserConfig]

    async def _generate_title(self, active: ActiveSession, events: list[dict[str, Any]]) -> str: ...


def _logger() -> Any:
    engine_module = sys.modules.get("carapace.session.engine")
    if engine_module is None:
        return logger
    return getattr(engine_module, "logger", logger)


class SessionModelMixin(SessionModelHost):
    def _default_model_id(self, owner: str, role: ModelType) -> str:
        return session_default_model(self._config, self._user_config_for(owner), role).model

    def model_id(self, active: ActiveSession, role: ModelType) -> str:
        """The catalog id of the model that *role* runs on: the session's selection, or else its owner's default."""
        selected: str | None = getattr(active, f"{role}_model_name")
        return selected or self._default_model_id(active.owner, role)

    def set_sentinel_model(self, active: ActiveSession) -> None:
        """Put the sentinel on the session's model. Raises if that model is disabled or can't be built."""
        if active.sentinel is None:
            return
        active.sentinel_outdated = True
        active.sentinel.set_model(self.model_id(active, "sentinel"))
        active.sentinel_outdated = False

    def _try_sentinel_model(self, active: ActiveSession) -> None:
        """``set_sentinel_model()`` outside a turn, where nobody would see the error: the next turn reports it."""
        try:
            self.set_sentinel_model(active)
        except Exception as exc:
            _logger().warning(f"The sentinel of session {active.state.session_id} can't use its model: {exc}")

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
        """Turn-level gate for the models of the session.

        Only the agent model is resolved per turn, so the sentinel, title and compaction models would
        otherwise keep running on a stale model object after their catalog row was switched off.
        """
        entries = {e.model_id: e for e in self.available_model_entries}
        for role in get_args(ModelType):
            name = self.model_id(active, role)
            entry = entries.get(name)
            if entry is not None and not entry.usable:
                raise DisabledModelError(f"{role} model {name!r} is disabled — select another model")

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
            if active.sentinel is None:
                continue
            active.sentinel_outdated = True
            try:
                active.sentinel.set_model_runtime(
                    model=self.model_id(active, "sentinel"),
                    model_factory=model_factory,
                    model_entry_resolver=self._resolve_model_entry,
                )
                active.sentinel_outdated = False
            except Exception as exc:
                selected = active.sentinel_model_name
                _logger().warning(
                    f"The sentinel of session {active.state.session_id} can't use its model after a platform config "
                    + f"update: {exc}. {'Its next turn reports it.' if selected is None else 'It loses its selection.'}"
                )
                if selected is None or isinstance(exc, DisabledModelError):
                    continue
                active.sentinel_model_name = None
                active.state.sentinel_model_name = None
                self._session_mgr.save_state(active.state)
                self._try_sentinel_model(active)

    def reset_user_models(self, user: str) -> None:
        """Rebuild the cached models of *user*'s active sessions.

        Needed when the user's default models change, and when their ChatGPT subscription login does: cached
        models hold the provider of the previous login and would keep using its credentials.
        """
        for active in self._active.values():
            if active.owner != user:
                continue
            active.agent_model = None
            self._try_sentinel_model(active)

    def _restore_persisted_model_overrides(self, active: ActiveSession) -> None:
        """Validate restored overrides, falling back to defaults when they are no longer usable.

        A disabled model is kept as the override: no silent fallback, the next request fails with
        the disabled-model error so the user sees why nothing runs.
        """
        state_changed = False
        for role in get_args(ModelType):
            name: str | None = getattr(active, f"{role}_model_name")
            if name is None:
                continue
            try:
                model = self._resolve_model(name, active.owner)
            except DisabledModelError:
                continue
            except Exception as exc:
                _logger().warning(
                    f"Persisted {role} model override {name!r} for session {active.state.session_id} "
                    + f"is no longer valid: {exc}. Falling back to the default."
                )
                self._apply_model_override(active, role, None)
                state_changed = True
            else:
                if role == "agent":
                    active.agent_model = model
        self._try_sentinel_model(active)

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
            self._try_sentinel_model(active)
        elif model_type == "title":
            active.title_model_name = name
            active.state.title_model_name = name
        elif model_type == "compaction":
            active.compaction_model_name = name
            active.state.compaction_model_name = name

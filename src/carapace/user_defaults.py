from __future__ import annotations

from pydantic import BaseModel

from .memory.models import ModelRole
from .models.config import Config
from .models.session import ModelType, SessionBudget
from .models.user import UserConfig


def effective_user_budget(config: Config, user_config: UserConfig) -> SessionBudget:
    if user_config.budgets.has_any_limit:
        return user_config.budgets.model_copy(deep=True)
    return config.agent.default_session_budget.model_copy(deep=True)


class DefaultModel(BaseModel):
    model: str
    # The user's own default, not the platform's.
    own: bool


def session_default_model(config: Config, user_config: UserConfig, role: ModelType) -> DefaultModel:
    """The model of a session that selects none for *role*: the user's own default, or else the platform's.

    An own default that was removed from the catalog doesn't count. A disabled one does, and a turn reports it.
    """
    agent = config.agent
    own: str | None = getattr(user_config.default_models, role)
    if own is not None and any(entry.model_id == own for entry in agent.available_models):
        return DefaultModel(model=own, own=True)
    match role:
        case "agent":
            platform = agent.model
        case "sentinel":
            platform = agent.sentinel_model
        case "title":
            platform = agent.title_model
        case "compaction":
            platform = agent.compaction_model or agent.title_model
    return DefaultModel(model=platform, own=False)


def effective_memory_model(config: Config, user_config: UserConfig, role: ModelRole) -> str:
    agent = config.agent
    match role:
        case ModelRole.memory_low:
            return user_config.default_models.memory_low or agent.memory_low_model or agent.sentinel_model
        case ModelRole.memory_high:
            return user_config.default_models.memory_high or agent.memory_high_model or agent.model


def effective_memory_prompt_budget(config: Config, user_config: UserConfig) -> int:
    budget = user_config.memory.prompt_budget_tokens
    return config.agent.memory_prompt_budget_tokens if budget is None else budget

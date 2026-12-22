from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model

from ..builder.skill_builds import SkillBuilds
from ..credentials.redaction import VendedCredentials
from ..git.store import GitStore
from ..llm import ProviderCompaction
from ..models.config import Config
from ..models.credentials import CredentialRegistryProtocol
from ..models.session import SessionState, SessionVisibility
from ..models.skills import SkillInfo
from ..models.tooling import ToolCallCallback, ToolResult
from ..sandbox.manager import SandboxManager
from ..security.context import SessionSecurity
from ..usage import UsageTracker
from .autonomy import AutonomyStreak


class TaskDone(BaseModel):
    """Explicit unattended completion output for successful runs."""

    result: str


class TaskFailed(BaseModel):
    """Explicit unattended completion output for blocked or failed runs."""

    problem: str


class Deps(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    config: Config
    data_dir: Path
    knowledge_dir: Path
    session_state: SessionState
    sandbox: SandboxManager
    security: SessionSecurity
    git_store: GitStore
    skill_catalog: list[SkillInfo] = []
    # Whether the read tool returns images; frozen per session, see ImageSupport.
    accepts_images: bool = False
    # The skills the session's automation allows; None for every skill (docs/automations.md, "Access").
    allowed_skills: frozenset[str] | None = None
    skill_builds: SkillBuilds
    agent_model: Model
    agent_model_id: str = Field(
        description="carapace-registered model id (custom id or provider:name); usage keys, not provider wire ids.",
    )

    tool_call_callback: ToolCallCallback | None = None
    tool_result_callback: Callable[[ToolResult], None] | None = None
    append_session_events: Callable[[list[dict[str, Any]]], None] | None = None
    load_session_events: Callable[[], list[dict[str, Any]]]
    # Persists session_state right away, for changes that must survive a failed turn (which saves no state).
    save_session_state: Callable[[], None]
    # Notes that the session's owner activated this skill now: hot sandboxes prefetch recently used skills.
    record_skill_use: Callable[[str], None]
    # Moves the session as the agent: to the foreground with a reason, to the background without.
    move_session: Callable[[SessionVisibility, str | None], Awaitable[None]]
    usage_tracker: UsageTracker
    autonomy: AutonomyStreak
    # Compacts the run's history before a model request, or returns None to keep it.
    compact_history: Callable[[list[ModelMessage]], Awaitable[list[ModelMessage] | None]] | None = None
    # Set when the agent model compacts server-side; local compaction inside the run is then off.
    provider_compaction: ProviderCompaction | None = None
    # Called with the provider's error when it rejects server-side compaction itself.
    reject_provider_compaction: Callable[[str], None] | None = None
    credential_registry: CredentialRegistryProtocol
    # The credential values the sandbox received, replaced in every tool result (docs/credentials.md).
    vended_credentials: VendedCredentials
    # Takes the queued messages the user marked "send now", as the running turn gets them; their prompts.
    hand_over_messages: Callable[[], list[str]] | None = None

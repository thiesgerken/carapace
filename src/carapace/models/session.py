from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .automations import AutomationTriggerKind
from .skills import SkillInfo


class SessionBudget(BaseModel):
    """Session limits; ``None`` means no limit, and 0 is normalized to ``None``."""

    model_config = ConfigDict(extra="forbid")

    input_tokens: int | None = None
    output_tokens: int | None = None
    # Billed per token; subscription usage costs nothing here.
    cost_usd: Decimal | None = None
    # List price of everything, subscription usage included.
    equivalent_cost_usd: Decimal | None = None
    tool_calls: int | None = None
    # Tool call attempts since the last human interaction (the autonomous streak).
    autonomous_tool_calls: int | None = None

    @model_validator(mode="after")
    def _normalize_limits(self) -> SessionBudget:
        for field in type(self).model_fields:
            limit = getattr(self, field)
            if limit is None:
                continue
            if limit < 0:
                raise ValueError(f"budget.{field} must be >= 0")
            if limit == 0:
                setattr(self, field, None)
        return self

    @property
    def has_any_limit(self) -> bool:
        return any(getattr(self, field) is not None for field in type(self).model_fields)


class SessionAttributes(BaseModel):
    private: bool = Field(default=False, description="Exclude this session from knowledge commits.")
    archived: bool = Field(default=False, description="Hide this session from the default active session list.")
    pinned: bool = Field(default=False, description="Keep this session pinned to the top of session lists.")
    favorite: bool = Field(default=False, description="Mark this session as a favorite in the UI.")
    unattended: bool = Field(
        default=False,
        description="Run without a user approval path. This is set on creation or fork and cannot be changed in place.",
    )
    ask_mode: bool = Field(
        default=False,
        description=(
            "Restrict the agent to read-only operations outside the sandbox while " + "keeping sentinel review enabled."
        ),
    )
    yolo_mode: bool = Field(
        default=False,
        description="Bypass sentinel review and allow operations immediately.",
    )

    @model_validator(mode="after")
    def _validate_modes(self) -> SessionAttributes:
        if self.ask_mode and self.yolo_mode:
            raise ValueError("session attributes ask_mode and yolo_mode are mutually exclusive")
        return self


class ImageSupport(BaseModel):
    """Whether *model* takes images, frozen for a session: the read tool's description depends on it, and a catalog
    sync that changed it would invalidate the whole cached conversation."""

    model: str
    accepted: bool


class MemorySnapshot(BaseModel):
    """The memory block of the agent's system prompt, frozen for a session.

    A changed system prompt invalidates the whole cached conversation behind it, so the block is
    rendered once and only refreshed when compaction rewrites the history anyway.
    """

    # Empty when memory in the prompt is off or nothing was selected.
    text: str
    as_of: datetime


class TurnTrigger(BaseModel):
    """Which automation and which kind of trigger started a turn: stored on the turn's user event, which the UI
    shows as a trigger header instead of a user bubble. The name is the automation's at the time, so a later rename or
    deletion leaves the conversation as it was."""

    automation_id: str
    automation_name: str
    automation_icon: str | None = None
    kind: AutomationTriggerKind
    triggered_at: datetime


class SessionAutomationRunContext(BaseModel):
    automation_id: str
    trigger_kind: AutomationTriggerKind
    triggered_at: datetime
    data: str | None = None
    cron_expression: str | None = None


class SessionFork(BaseModel):
    """Where a forked session came from. Its first ``event_count`` events are the source's, copied
    with their original timestamps, so consumers of the knowledge archive (search indexes) can tell
    them apart from the turns written in the fork."""

    session_id: str
    event_count: int


class SessionStatus(BaseModel):
    """What a session list row shows besides the session's metadata. Independent flags: which one
    wins the row's single icon is the client's choice."""

    # A running turn waits on the user's approval or escalation answer.
    needs_you: bool = False
    running: bool = False
    # The agent replied after the user last looked at the session.
    unread: bool = False
    # The latest turn failed and the user has not looked at the session since.
    failed: bool = False


# Who started the session: the user (web UI or API), or an automation run. It never changes, unlike the owner.
SessionOrigin = Literal["user", "automation"]


# Foreground is the user's normal field of view; background sessions are alive and reachable, but out of the way.
# Independent of archived, pinned and read: only an explicit move changes it.
SessionVisibility = Literal["foreground", "background"]
# Who moved a session: the user, the agent (part of #827's agent side) or carapace itself.
VisibilityActor = Literal["user", "agent", "system"]


# Why carapace itself brings a session forward: a code the client translates, unlike the agent's own words.
VisibilityCause = Literal["needs_approval"]


class VisibilityMove(BaseModel):
    """The latest move of a session. Kept in the state: retry and reset rewrite the event log, events included."""

    actor: VisibilityActor
    # The agent's words on why it brought the session forward; None for every other move.
    reason: str | None
    # carapace's reason for bringing it forward; None for every other move.
    cause: VisibilityCause | None


class SessionOwner(BaseModel):
    """What a session belongs to now, independent of its origin: a user's chat can be an automation's persistent
    session, and an automation's runs lose their owner with the automation."""

    kind: Literal["automation"]
    id: str


class SessionState(BaseModel):
    session_id: str
    origin: SessionOrigin
    owner: SessionOwner | None = None
    visibility: SessionVisibility
    title: str | None = None
    agent_model_name: str | None = None
    sentinel_model_name: str | None = None
    title_model_name: str | None = None
    compaction_model_name: str | None = None
    attributes: Annotated[SessionAttributes, Field(default_factory=SessionAttributes)]
    approved_operations: Annotated[list[str], Field(default_factory=list)]
    budget: Annotated[SessionBudget, Field(default_factory=SessionBudget)]
    created_at: datetime
    last_active: datetime
    latest_automation_run: SessionAutomationRunContext | None = None
    # The turn that runs now. Set before its first user event and cleared after its end, so a turn still named
    # here at startup was cut off by the server's death; an open turn in the events alone may be a rewind.
    running_turn_id: str | None = None
    knowledge_last_committed_at: datetime | None = None
    knowledge_last_archive_path: str | None = None
    knowledge_last_export_hash: str | None = None
    knowledge_last_commit_trigger: str | None = None
    forked_from: SessionFork | None = None
    latest_move: VisibilityMove | None = None
    # None until the session's first agent prompt is built, and again after compaction.
    memory: MemorySnapshot | None = None
    # The skill catalog of the agent's prompt, frozen like the memory block and refreshed with it.
    skill_catalog: list[SkillInfo] | None = None
    # For the model of the last turn: another model misses the cache anyway, so it takes its current value.
    image_support: ImageSupport | None = None
    # The skills read_skill read in this session: only their commands are in the sandbox's skill profile.
    activated_skills: Annotated[list[str], Field(default_factory=list)]
    # Provider timestamp of the newest measured agent response when the history was last compacted:
    # input-token measurements up to it describe the history before that compaction. The provider's own
    # clock on both sides, so clock skew cannot make a fresh measurement look stale.
    compacted_through: datetime | None = None

    @classmethod
    def now(
        cls,
        *,
        session_id: str,
        origin: SessionOrigin,
        owner: SessionOwner | None = None,
        visibility: SessionVisibility = "foreground",
        title: str | None = None,
        private: bool = False,
        unattended: bool = False,
        ask_mode: bool = False,
        yolo_mode: bool = False,
        approved_operations: list[str] | None = None,
    ) -> SessionState:
        ts = datetime.now(tz=UTC)
        return cls(
            session_id=session_id,
            origin=origin,
            owner=owner,
            visibility=visibility,
            title=title,
            attributes=SessionAttributes(
                private=private,
                unattended=unattended,
                ask_mode=ask_mode,
                yolo_mode=yolo_mode,
            ),
            approved_operations=approved_operations or [],
            budget=SessionBudget(),
            created_at=ts,
            last_active=ts,
        )

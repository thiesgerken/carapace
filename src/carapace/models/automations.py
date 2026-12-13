from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import regex
from croniter import CroniterBadCronError, croniter
from pydantic import BaseModel, Field, field_validator, model_validator

from ..usernames import normalize_username

AutomationTriggerKind = Literal["api", "cron", "manual"]
_EMOJI = regex.compile(
    r"[0-9#*]\uFE0F?\u20E3|(?=\p{Emoji_Presentation}|\p{Extended_Pictographic}\uFE0F|\p{Regional_Indicator})\X"
)
# queued until a turn takes the run, running while it runs, then how that turn ended.
AutomationRunOutcome = Literal["queued", "running", "ok", "failed", "cancelled"]


class AutomationRun(BaseModel):
    """One run of an automation (see docs/automations.md, "Run history")."""

    id: str
    automation_id: str
    trigger_kind: AutomationTriggerKind
    triggered_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    outcome: AutomationRunOutcome
    session_id: str
    turn_id: str | None
    # The user messages of that turn, each taking an equal share of its cost: for the cost, not for clients.
    turn_messages: int | None = Field(default=None, exclude=True)


class AutomationCronTrigger(BaseModel):
    type: Literal["cron"] = "cron"
    expression: str
    timezone: str | None = Field(
        default=None,
        description="IANA time zone name such as 'UTC' or 'Europe/Berlin'.",
    )

    @model_validator(mode="after")
    def _validate_trigger(self) -> AutomationCronTrigger:
        expression = self.expression.strip()
        if not expression:
            raise ValueError("automation cron trigger expression must not be empty")
        try:
            croniter(expression, datetime.now(tz=UTC))
        except CroniterBadCronError as exc:
            raise ValueError(f"invalid cron expression: {expression!r}") from exc
        self.expression = expression

        if self.timezone is None:
            return self
        timezone = self.timezone.strip()
        if not timezone:
            raise ValueError("automation cron trigger timezone must not be empty")
        try:
            ZoneInfo(timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(
                "automation cron trigger timezone must be an IANA time zone name such as 'UTC' or 'Europe/Berlin'"
            ) from exc
        self.timezone = timezone
        return self


def _distinct_names(values: list[str], what: str) -> list[str]:
    if any(not value.strip() for value in values):
        raise ValueError(f"{what} must not be empty")
    if len(set(values)) != len(values):
        raise ValueError(f"{what} must not repeat")
    return values


class CredentialLimit(BaseModel):
    """The credentials an automation's sessions may receive: the vault paths bound to a slot of one of its skills in
    skills/config.json, plus *extra* (see docs/automations.md, "Access")."""

    extra: Annotated[list[str], Field(default_factory=list)]

    @field_validator("extra")
    @classmethod
    def _validate_extra(cls, extra: list[str]) -> list[str]:
        return _distinct_names(extra, "extra credential vault paths")


class AutomationDefinitionInput(BaseModel):
    id: str
    name: str
    enabled: bool = True
    triggers: Annotated[list[AutomationCronTrigger], Field(default_factory=list)]
    prompt: str
    private: bool = False
    unattended: bool = True
    ask_mode: bool = False
    yolo_mode: bool = False
    archive_previous_sessions: bool = False
    # The sessions its runs create start in the background. A session it reuses is never moved.
    start_in_background: bool = False
    persistent_session_id: str | None = Field(
        default=None,
        description="An attended session ID, or '@new' on POST or PUT to create one in the background on save.",
    )
    agent_model_name: str | None = None
    sentinel_model_name: str | None = None
    title_model_name: str | None = None
    # Sessions of this automation are excluded from long-term memory unless it opts in.
    memory_enabled: bool = False
    # The automation's agent gets the memory block in its system prompt. Separate from memory_enabled on
    # purpose: an automation that reads memory (a daily digest) must not be extracted back into it unless
    # it also opts in there, or its own summaries of memory would feed the next digests.
    memory_context: bool = False
    # One emoji, shown where the automation shows with the generic automation icon otherwise.
    icon: str | None = None
    # The skills its sessions see; None is every skill. Applies only to the sessions it creates.
    skills: list[str] | None = None
    # None is no limit. A new automation starts limited to its declared credentials, however it is created.
    credentials: CredentialLimit | None = Field(default_factory=CredentialLimit)
    # Whether the sessions it creates may push to the knowledge repo. A new automation may not.
    knowledge_push: bool = False

    @field_validator("skills")
    @classmethod
    def _validate_skills(cls, skills: list[str] | None) -> list[str] | None:
        return None if skills is None else _distinct_names(skills, "automation skills")

    @field_validator("icon")
    @classmethod
    def _validate_icon(cls, icon: str | None) -> str | None:
        # One grapheme cluster (flags, skin tones, ZWJ and keycap sequences are one) that shows as an emoji: a symbol
        # like © only with its emoji variation selector, and no letters or bare digits.
        if icon is not None and not regex.fullmatch(_EMOJI, icon):
            raise ValueError("automation icon must be a single emoji")
        return icon

    @model_validator(mode="after")
    def _validate_automation(self) -> AutomationDefinitionInput:
        def normalize_optional_model_name(value: str | None) -> str | None:
            if value is None:
                return None
            normalized = value.strip()
            return normalized or None

        self.id = self.id.strip()
        if not self.id:
            raise ValueError("automation id must not be empty")

        self.name = self.name.strip()
        if not self.name:
            raise ValueError("automation name must not be empty")

        self.prompt = self.prompt.strip()
        if not self.prompt:
            raise ValueError("automation prompt must not be empty")

        self.agent_model_name = normalize_optional_model_name(self.agent_model_name)
        self.sentinel_model_name = normalize_optional_model_name(self.sentinel_model_name)
        self.title_model_name = normalize_optional_model_name(self.title_model_name)

        if self.ask_mode and self.yolo_mode:
            raise ValueError("automation ask_mode and yolo_mode are mutually exclusive")

        if self.persistent_session_id is None:
            return self

        persistent_session_id = self.persistent_session_id.strip()
        if not persistent_session_id:
            raise ValueError("automation persistent_session_id must not be empty when set")
        if self.unattended:
            raise ValueError("automation unattended must be false when persistent_session_id is set")
        if any((self.private, self.ask_mode, self.yolo_mode)):
            raise ValueError("automation session mode overrides cannot be used with persistent_session_id")
        if any((self.agent_model_name, self.sentinel_model_name, self.title_model_name)):
            raise ValueError("automation model overrides cannot be used with persistent_session_id")
        if self.archive_previous_sessions:
            raise ValueError("automation archive_previous_sessions cannot be used with persistent_session_id")
        if self.start_in_background:
            raise ValueError("automation start_in_background cannot be used with persistent_session_id")
        self.persistent_session_id = persistent_session_id
        return self


class AutomationDefinition(AutomationDefinitionInput):
    user: str

    @model_validator(mode="after")
    def _validate_owner(self) -> AutomationDefinition:
        self.user = normalize_username(self.user)
        return self


class AutomationsFile(BaseModel):
    automations: Annotated[list[AutomationDefinition], Field(default_factory=list)]

    @model_validator(mode="after")
    def _validate_unique_ids(self) -> AutomationsFile:
        seen: set[str] = set()
        for automation in self.automations:
            if automation.id in seen:
                raise ValueError(f"duplicate automation id: {automation.id}")
            seen.add(automation.id)
        return self

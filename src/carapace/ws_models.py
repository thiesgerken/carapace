from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from .models.git import LeftOutPaths
from .models.session import (
    SessionAutomationRunContext,
    SessionBudget,
    SessionVisibility,
    TurnTrigger,
    VisibilityActor,
    VisibilityCause,
)
from .models.tooling import ExecStreams, SentFileInfo
from .security.context import ApprovalSource, ApprovalVerdict
from .spans import SpanNotice
from .usage import BudgetGauge, LlmContextStatus, LlmRequestPhase, LlmSource

FinalStatus = Literal["success", "warning"]

# --- What a client hands the engine over REST (the socket only sends) ---


class Attachment(BaseModel):
    """A file the user uploaded into the sandbox before sending a message.

    ``file_id``/``size``/``mime`` are populated once the upload is persisted
    server-side (so it stays viewable/downloadable after the sandbox is gone).
    """

    name: str
    path: str
    file_id: str | None = None
    size: int | None = None
    mime: str | None = None


class TurnMessage(BaseModel):
    """A user message a turn answers: typed by the user, or a run with its automation's *trigger*."""

    content: str
    attachments: list[Attachment] = []
    trigger: TurnTrigger | None = None
    # A run's context as it fired (payload, cron expression): the turn that answers it makes the last run among its
    # starting messages the session's latest run. Not part of the user event.
    run_context: SessionAutomationRunContext | None = None
    # The run's record in the automation's run history, which follows the turn that takes it. Not part of the event.
    run_id: str | None = None

    @classmethod
    def from_event(cls, event: dict[str, Any]) -> TurnMessage:
        """The message a user event records."""
        return cls(
            content=event["content"],
            attachments=[Attachment.model_validate(a) for a in event.get("attachments", [])],
            trigger=TurnTrigger.model_validate(event["trigger"]) if "trigger" in event else None,
        )

    def to_event(self, turn_id: str) -> dict[str, Any]:
        """The user event that records this message in turn *turn_id*."""
        event: dict[str, Any] = {"role": "user", "content": self.content, "turn_id": turn_id}
        if self.attachments:
            event["attachments"] = [att.model_dump() for att in self.attachments]
        if self.trigger is not None:
            event["trigger"] = self.trigger.model_dump(mode="json")
        return event


class MessageStarted(BaseModel):
    """A sent message started a turn: the session was idle."""

    outcome: Literal["started"] = "started"
    turn_id: str


class MessageQueued(BaseModel):
    """A sent message waits in the queue: a turn runs, or the history is being compacted."""

    outcome: Literal["queued"] = "queued"
    queued_message_id: str


class QueuedMessage(TurnMessage):
    """A user message or run that waits in its session's queue for the agent."""

    id: str
    # Kept with the row for the turn that takes it, not sent to clients: the trigger is what they show.
    run_context: SessionAutomationRunContext | None = Field(default=None, exclude=True)
    run_id: str | None = Field(default=None, exclude=True)
    # Marked to be handed to the running turn at its next model call (#840).
    send_now: bool = False
    created_at: datetime


class ApprovalResponse(BaseModel):
    """The user's decision on a tool approval request, for the turn that waits on it."""

    tool_call_id: str
    approved: bool
    message: str | None = None


EscalationDecision = Literal["allow", "deny"]


class EscalationResponse(BaseModel):
    """The user's decision on a sentinel escalation (domain, credential or git push), for the turn that waits on it."""

    request_id: str
    decision: EscalationDecision
    message: str | None = None


# --- Server → Client ---


class TokenChunk(BaseModel):
    type: Literal["token"] = "token"
    content: str
    # Sent on connect: everything the running request wrote that no saved message holds yet. It replaces
    # what the client's open bubble has, where a live chunk is appended.
    replayed: bool = False


class ThinkingChunk(BaseModel):
    type: Literal["thinking"] = "thinking"
    content: str
    # Sent on connect: the running request's thinking so far, replacing what the client's open bubble has.
    replayed: bool = False


class ToolCallInfo(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    tool: str
    args: dict[str, Any]
    detail: str
    approval_source: ApprovalSource | None = None
    approval_verdict: ApprovalVerdict | None = None
    approval_explanation: str | None = None
    # What the sentinel told the agent about an operation it allowed.
    approval_comment: str | None = None
    tool_id: str | None = None
    parent_tool_id: str | None = None
    # The model's id for the call (``ToolCallStart.tool_call_id``); ``None`` for calls the model
    # did not make, such as a proxy domain check inside an exec.
    tool_call_id: str | None = None


class ToolResultInfo(BaseModel):
    type: Literal["tool_result"] = "tool_result"
    tool: str
    result: str
    exit_code: int = 0
    tool_id: str | None = None
    tool_call_id: str | None = None
    files: list[SentFileInfo] | None = None
    # Only on an exec whose command finished; ``result`` stays the text the agent read.
    streams: ExecStreams | None = None
    # Only on a read_skill that read the skill: mkSkill's icon (one emoji or ``lucide:<name>``) for its card.
    skill_icon: str | None = None
    # None for a call that was never recorded (list_skills).
    duration_ms: int | None = None


class ToolCallStart(BaseModel):
    """Server → Client: the agent model started writing a tool call; its args follow as deltas.

    Only a preview: the call runs (and shows up as ``ToolCallInfo`` with the same ``tool_call_id``)
    once the model finished it and the security gate let it through. Not persisted.
    """

    type: Literal["tool_call_start"] = "tool_call_start"
    tool_call_id: str
    tool: str


class ToolCallDelta(BaseModel):
    """Server → Client: the next piece of a streaming call's raw JSON args text, to be appended."""

    type: Literal["tool_call_delta"] = "tool_call_delta"
    tool_call_id: str
    args_delta: str


class ToolCallEnd(BaseModel):
    """Server → Client: the model stopped writing the call.

    ``aborted`` is false when the args are complete (the call goes to the gate next) and true when
    the request was cancelled or failed while the call was still being written.
    """

    type: Literal["tool_call_end"] = "tool_call_end"
    tool_call_id: str
    aborted: bool


ToolCallStream = ToolCallStart | ToolCallDelta | ToolCallEnd


class ApprovalRequest(BaseModel):
    type: Literal["approval_request"] = "approval_request"
    tool_call_id: str
    tool: str
    args: dict[str, Any]
    explanation: str = ""


class DomainAccessApprovalRequest(BaseModel):
    """Server → Client: sentinel is waiting for a domain access decision."""

    type: Literal["domain_access_approval_request"] = "domain_access_approval_request"
    request_id: str
    domain: str
    command: str  # the exec command that triggered this connection attempt


class GitPushApprovalRequest(BaseModel):
    """Server → Client: sentinel is waiting for a git push decision."""

    type: Literal["git_push_approval_request"] = "git_push_approval_request"
    request_id: str
    ref: str
    explanation: str
    changed_files: list[str]
    # Files missing from `changed_files`, which is capped.
    changed_files_left_out: list[LeftOutPaths]


class CredentialApprovalRequest(BaseModel):
    """Server → Client: sentinel escalated a credential request, or an up-front request with domains, to the user."""

    type: Literal["credential_approval_request"] = "credential_approval_request"
    request_id: str
    vault_paths: list[str]
    names: list[str]
    descriptions: list[str]
    domains: list[str]
    explanation: str = ""


class TurnUsageBreakdownPct(BaseModel):
    """Tiktoken prompt-mix percents for the last agent request (sum 100)."""

    system: float
    user: float
    assistant: float
    tool_calls: float
    tool_returns: float
    other: float


class LlmActivity(BaseModel):
    request_id: str
    source: LlmSource
    model: str | None = None
    phase: LlmRequestPhase
    started_at: datetime
    first_thinking_at: datetime | None = None
    last_thinking_at: datetime | None = None
    first_text_at: datetime | None = None
    tool_name: str | None = None
    streamed_chars: int = 0


class TurnUsage(BaseModel):
    """Token counts from the last LLM request of a turn."""

    input_tokens: int = 0
    output_tokens: int = 0
    breakdown_pct: TurnUsageBreakdownPct | None = None
    model: str | None = None
    context_cap_tokens: int | None = None
    ttft_ms: int | None = None
    total_duration_ms: int | None = None
    reasoning_duration_ms: int | None = None
    reasoning_tokens: int | None = None
    started_at: datetime | None = None
    first_thinking_at: datetime | None = None
    last_thinking_at: datetime | None = None
    first_text_at: datetime | None = None
    completed_at: datetime | None = None
    budget_gauges: list[BudgetGauge] = []


class Done(BaseModel):
    type: Literal["done"] = "done"
    content: str
    thinking: str | None = None
    usage: TurnUsage | None = None
    final_status: FinalStatus | None = None
    # Links the finished turn's last bubble to its timeline in the debug view.
    turn_id: str


class ErrorMessage(BaseModel):
    type: Literal["error"] = "error"
    detail: str
    turn_terminal: bool = False
    # Set on the error that ended a turn, linking it to its timeline in the debug view.
    turn_id: str | None = None
    # On an unexpected error: the server-side traceback, shown collapsed under the short ``detail``.
    traceback: str | None = None


class Cancelled(BaseModel):
    """Server → Client: confirms that the agent turn was cancelled."""

    type: Literal["cancelled"] = "cancelled"
    detail: str = "Agent cancelled."
    turn_id: str


class SessionTitleUpdate(BaseModel):
    """Server → Client: updated session title."""

    type: Literal["session_title"] = "session_title"
    title: str
    usage: TurnUsage | None = None


class VisibilityChanged(BaseModel):
    """Server → Client: the session moved to the foreground or the background; *event_index* is its event line."""

    type: Literal["visibility_changed"] = "visibility_changed"
    visibility: SessionVisibility
    actor: VisibilityActor
    reason: str | None = None
    cause: VisibilityCause | None = None
    timestamp: datetime
    event_index: int


class LlmActivityUpdate(BaseModel):
    """Server → Client: current in-flight LLM activity changed."""

    type: Literal["llm_activity"] = "llm_activity"
    activity: LlmActivity | None = None


class LlmContextUpdate(BaseModel):
    """Server → Client: an agent role's latest LLM context changed. Clients fetch it via REST."""

    type: Literal["llm_context"] = "llm_context"
    role: LlmSource
    request_id: str
    status: LlmContextStatus


class SpanUpdate(SpanNotice):
    """Server → Client: a timing span of the running turn started or ended. Clients fetch the timeline via REST."""

    type: Literal["span"] = "span"
    # Sent again on connect for a span still running: a client may restart the spinner of a call it had to
    # stop when its connection dropped, which a live notice must never do (reused provider call ids).
    replayed: bool = False


class StatusUpdate(BaseModel):
    """Server → Client: session status on connect and after a budget change.

    ``usage`` carries the last agent-turn usage for the context bar and the budget gauges, ``budget`` the
    limits themselves, so every client's session drawer follows ``/budget`` and edits from other clients.
    """

    type: Literal["status"] = "status"
    agent_running: bool
    usage: TurnUsage | None = None
    llm_activity: LlmActivity | None = None
    budget: SessionBudget


class UserMessageNotification(BaseModel):
    """Server → Client: a user message arrived (from another channel)."""

    type: Literal["user_message"] = "user_message"
    content: str
    # The turn the message belongs to: all user messages of a turn share its id.
    turn_id: str
    attachments: list[Attachment] = []
    trigger: TurnTrigger | None = None


class QueueUpdate(BaseModel):
    """Server → Client: the session's whole queue, in order, after every change and on connect."""

    type: Literal["queue"] = "queue"
    messages: list[QueuedMessage]


ServerEnvelope = (
    TokenChunk
    | ThinkingChunk
    | ToolCallInfo
    | ToolResultInfo
    | ToolCallStart
    | ToolCallDelta
    | ToolCallEnd
    | ApprovalRequest
    | DomainAccessApprovalRequest
    | GitPushApprovalRequest
    | CredentialApprovalRequest
    | Done
    | ErrorMessage
    | Cancelled
    | SessionTitleUpdate
    | VisibilityChanged
    | LlmActivityUpdate
    | LlmContextUpdate
    | SpanUpdate
    | StatusUpdate
    | UserMessageNotification
    | QueueUpdate
)

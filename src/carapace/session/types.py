"""Shared session datatypes and channel-facing protocols.

This module holds the lightweight state containers and subscriber protocol
used across the session package. It intentionally stays free of execution
logic so engine, turns, and channel integrations can share the same types
without creating circular runtime dependencies.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model

from ..agent.autonomy import AutonomyStreak
from ..credentials.redaction import VendedCredentials
from ..models.git import LeftOutPaths
from ..models.session import SessionBudget, SessionState, TurnTrigger
from ..models.tooling import ToolResult
from ..security.context import ApprovalSource, ApprovalVerdict, SessionSecurity
from ..security.sentinel import Sentinel
from ..spans import SpanNotice, SpanStatus, TurnTrace
from ..usage import LlmContextStatus, LlmRequestLog, LlmRequestState, LlmSource, UsageTracker
from ..ws_models import (
    ApprovalRequest,
    ApprovalResponse,
    FinalStatus,
    QueuedMessage,
    ToolCallStream,
    TurnUsage,
    VisibilityChanged,
)
from .escalation_waiters import EscalationWaiters
from .live_stream import LiveStream


@dataclass(frozen=True, slots=True)
class TurnEnd:
    """How a turn ended.

    *status* is how the turn is shown and counted (its root span, the failure marker). *answered* says whether
    the agent gave its reply, which lets the session go on with its queue: a ``task_failed`` verdict is answered
    yet failed, while a turn that raised or was stopped is neither answered nor ok.
    """

    status: SpanStatus
    answered: bool


TURN_FAILED = TurnEnd("error", answered=False)
TURN_INTERRUPTED = TurnEnd("interrupted", answered=False)


@runtime_checkable
class SessionSubscriber(Protocol):
    """Channel callback surface for session events."""

    async def on_queue(self, messages: list[QueuedMessage]) -> None: ...
    async def on_user_message(
        self,
        content: str,
        *,
        turn_id: str,
        attachments: list[Any] | None = None,
        trigger: TurnTrigger | None = None,
    ) -> None: ...
    async def on_tool_call(
        self,
        tool: str,
        args: dict[str, Any],
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
        tool_call_id: str | None = None,
        approval_comment: str | None = None,
    ) -> None: ...
    async def on_tool_result(self, result: ToolResult) -> None: ...
    async def on_tool_call_stream(self, msg: ToolCallStream) -> None: ...
    async def on_token(self, content: str) -> None: ...
    async def on_thinking_token(self, content: str) -> None: ...
    async def on_llm_activity(self, activity: LlmRequestState | None) -> None: ...
    async def on_llm_context(self, role: LlmSource, request_id: str, status: LlmContextStatus) -> None: ...
    async def on_span(self, notice: SpanNotice) -> None: ...
    async def on_status(
        self,
        *,
        agent_running: bool,
        usage: TurnUsage | None,
        llm_activity: LlmRequestState | None,
        budget: SessionBudget,
    ) -> None: ...
    async def on_done(
        self,
        content: str,
        usage: TurnUsage,
        *,
        turn_id: str,
        thinking: str | None = None,
        final_status: FinalStatus | None = None,
    ) -> None: ...
    # *turn_id* marks the error that ended that turn; other errors belong to no turn.
    async def on_error(self, detail: str, *, turn_id: str | None = None, traceback: str | None = None) -> None: ...
    async def on_cancelled(self, *, turn_id: str) -> None: ...
    async def on_approval_request(self, req: ApprovalRequest) -> None: ...
    async def on_domain_access_approval_request(self, request_id: str, domain: str, command: str) -> None: ...
    async def on_git_push_approval_request(
        self,
        request_id: str,
        ref: str,
        explanation: str,
        changed_files: list[str],
        changed_files_left_out: list[LeftOutPaths],
    ) -> None: ...
    async def on_title_update(self, title: str, usage: TurnUsage | None = None) -> None: ...
    async def on_visibility_changed(self, change: VisibilityChanged) -> None: ...
    async def on_domain_info(
        self,
        domain: str,
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
    ) -> None: ...
    async def on_git_push_info(
        self,
        ref: str,
        decision: str,
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
        approval_comment: str | None = None,
    ) -> None: ...
    async def on_credential_info(
        self,
        vault_path: str,
        name: str,
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
    ) -> None: ...
    async def on_credential_approval_request(
        self,
        request_id: str,
        vault_paths: list[str],
        names: list[str],
        descriptions: list[str],
        domains: list[str],
        explanation: str,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class RunningToolCall:
    tool_id: str
    # ``time.monotonic()`` when the call was recorded, for the result's duration.
    started: float


@dataclass(frozen=True, slots=True)
class ReviewRow:
    """The tool call row a boundary review writes to, and the card it was opened under."""

    tool_id: str
    parent_tool_id: str | None


@dataclass
class ActiveSession:
    """In-memory state for a currently active session."""

    state: SessionState
    # Username of the session owner: models are built for this user (per-user provider credentials).
    owner: str
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    security: SessionSecurity | None = None
    sentinel: Sentinel | None = None
    agent_task: asyncio.Task[TurnEnd] | None = None
    # The user messages the running turn has taken so far: each run among them carries one share of its cost.
    turn_messages: int = 0
    # A compaction or uncompaction rewriting the history: no turn may start on the history it replaces.
    rewriting_history: bool = False
    subscribers: list[SessionSubscriber] = field(default_factory=list)
    tool_approval_queue: asyncio.Queue[ApprovalResponse | None] = field(default_factory=asyncio.Queue)
    escalation_waiters: EscalationWaiters = field(default_factory=EscalationWaiters)
    usage_tracker: UsageTracker = field(default_factory=UsageTracker)
    autonomy: AutonomyStreak = field(default_factory=AutonomyStreak)
    # The credential values its sandbox received, replaced in tool results; never written to disk.
    vended_credentials: VendedCredentials = field(default_factory=VendedCredentials)
    llm_request_log: LlmRequestLog = field(default_factory=LlmRequestLog)
    llm_request_state: LlmRequestState | None = None
    # time.monotonic() of the last llm_activity broadcast, to throttle streamed-chars updates.
    llm_activity_sent_at: float = 0.0
    # Every request in flight, untracked and parallel ones included (``llm_request_state`` holds only
    # the latest tracked one): the timeline draws a running bar for each.
    llm_requests_in_flight: dict[str, LlmRequestState] = field(default_factory=dict)
    llm_request_thinking: dict[str, str] = field(default_factory=dict)
    live_stream: LiveStream = field(default_factory=LiveStream)
    # Spans of the running turn; flushed to the database when it ends.
    turn_trace: TurnTrace | None = None
    agent_model: Model | None = None
    agent_model_name: str | None = None
    sentinel_model_name: str | None = None
    # The sentinel still runs on another model than the session's. The next turn tries again, and reports why it can't.
    sentinel_outdated: bool = False
    title_model_name: str | None = None
    compaction_model_name: str | None = None
    # Models whose switch to local compaction (their provider rejected it) this transcript already shows.
    provider_compaction_rejections_shown: set[str] = field(default_factory=set)
    pending_approval_requests: list[dict[str, Any]] = field(default_factory=list)
    pending_escalations: list[dict[str, Any]] = field(default_factory=list)
    pending_notifications: dict[str, set[str]] = field(default_factory=dict)
    # The running turn brought the session forward with a push; its completion then pushes nothing more.
    asked_for_attention: bool = False
    # The push of carapace's move forward for a request, cleared once carapace moves the session back.
    approval_notification: str | None = None
    # Each agent tool call of the running turn that has not returned yet, by the model's tool_call_id.
    # Parallel calls run at once, so a result or an exec's boundary decision finds its own call's card
    # only through this.
    running_tool_calls: dict[str, RunningToolCall] = field(default_factory=dict)
    # The UI row of every boundary review that awaits its decision, by the exec that asked (None for a
    # request outside one, such as a push from the UI), the tool and what was asked for. Every review ends
    # with a decision, a refused one included; one that is cancelled leaves its entry, which only a
    # request without an exec for the same subject could find again.
    rows_under_review: dict[tuple[str | None, str, str], ReviewRow] = field(default_factory=dict)
    _pending_sends: set[asyncio.Task[Any]] = field(default_factory=set)


@dataclass
class TurnExecutionResult:
    """Successful turn output returned by the turn runner."""

    messages: list[ModelMessage]
    output: str
    thinking: str
    final_status: FinalStatus | None = None

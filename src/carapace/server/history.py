from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..models.git import LeftOutPaths
from ..models.session import SessionVisibility, TurnTrigger, VisibilityActor, VisibilityCause
from ..models.tooling import ExecStreams, SentFileInfo, normalize_tool_call_args
from ..security.context import ApprovalSource, ApprovalVerdict
from ..session.compaction import tool_return_is_compacted
from ..session.open_approvals import ApprovalDecisionSource
from ..session.timeline import TurnSummary, TurnTimeline, session_turns, turn_timeline
from ..usage import LlmContext, LlmRequestRecord
from ..ws_models import Attachment, FinalStatus
from .auth import owned_session_state, require
from .state import server_module

server = server_module()

router = APIRouter()

# ``memory`` is not bound to a session, so it never has a session LLM context.
DebugRole = Literal["agent", "sentinel", "titler", "compaction"]

_HistoryRole = Literal[
    "user",
    "assistant",
    "error",
    "thinking",
    "tool_call",
    "tool_result",
    "proxy_approval",
    "domain_access_approval",
    "approval_request",
    "approval_response",
    "git_push",
    "git_push_approval",
    "credential_approval",
    "compaction",
    "visibility",
]


class HistoryMessage(BaseModel):
    role: _HistoryRole
    content: str = ""
    final_status: FinalStatus | None = None
    event_index: int | None = None
    timestamp: str | None = None
    usage: dict[str, Any] | None = None
    partial: bool | None = None
    reasoning_duration_ms: int | None = None
    reasoning_tokens: int | None = None
    tool: str | None = None
    args: dict[str, Any] | None = None
    detail: str | None = None
    approval_source: ApprovalSource | None = None
    approval_verdict: ApprovalVerdict | None = None
    approval_explanation: str | None = None
    approval_comment: str | None = None
    result: str | None = None
    command: str | None = None
    request_id: str | None = None
    domain: str | None = None
    decision: str | None = None
    tool_call_id: str | None = None
    decision_source: ApprovalDecisionSource | None = None
    message: str | None = None
    explanation: str | None = None
    risk_level: str | None = None
    ref: str | None = None
    changed_files: list[str] | None = None
    # Older push approvals have none.
    changed_files_left_out: list[LeftOutPaths] | None = None
    vault_paths: list[str] | None = None
    names: list[str] | None = None
    descriptions: list[str] | None = None
    domains: list[str] | None = None
    tool_id: str | None = None
    model_tool_call_id: str | None = None
    parent_tool_id: str | None = None
    exit_code: int | None = None
    # On the user event that started a turn and the assistant event that ended it; turns from
    # before timelines have none.
    turn_id: str | None = None
    attachments: list[Attachment] | None = None
    # On the user event of a turn an automation started; older triggered turns have none.
    trigger: TurnTrigger | None = None
    # On a visibility event: where the session went, who moved it and, coming forward, why: the agent's reason or
    # carapace's cause.
    visibility: SessionVisibility | None = None
    actor: VisibilityActor | None = None
    reason: str | None = None
    cause: VisibilityCause | None = None
    files: list[SentFileInfo] | None = None
    # On a tool_result: a finished exec's streams, and how long any recorded call took. Results from
    # before these fields have neither.
    streams: ExecStreams | None = None
    duration_ms: int | None = None
    # On a read_skill result: the skill's icon for its card.
    skill_icon: str | None = None
    # Compaction annotation: {folded_into: node_id} on folded events, or
    # {orig_tokens, summary_tokens} on a compacted tool_result.
    compaction: dict[str, Any] | None = None
    # A provider-side compaction event: who compacted, and its readable summary if the provider has one.
    provider: str | None = None
    summary: str | None = None
    # Set instead of a summary when the provider failed to compact: why, and that carapace compacted locally.
    failed: str | None = None
    # With ``failed``: the provider refused the setting, so the model compacts locally from now on.
    rejected: bool | None = None
    # On the error event of a turn that stopped on an unexpected error.
    traceback: str | None = None


@router.get("/sessions/{session_id}/history", response_model=list[HistoryMessage], response_model_exclude_none=True)
async def get_session_history(
    session_id: str,
    user: Annotated[UserIdentity, Depends(require(Scope.history, Access.read))],
    limit: Annotated[int, Query()] = -1,
) -> list[HistoryMessage]:
    owned_session_state(session_id, user)

    events = server._engine.session_mgr.load_events(session_id)
    result = (
        [
            HistoryMessage.model_validate(
                {
                    **event,
                    "args": normalize_tool_call_args(event.get("tool", ""), event["args"])
                    if isinstance(event.get("args"), dict)
                    else event.get("args"),
                    "event_index": index,
                }
            )
            for index, event in enumerate(events)
        ]
        if events
        else [
            HistoryMessage.model_validate({**message.model_dump(mode="python"), "event_index": index})
            for index, message in enumerate(_history_from_messages(session_id))
        ]
    )

    _enrich_compaction_annotations(session_id, result)

    if limit > 0:
        result = result[-limit:]
    return result


def _enrich_compaction_annotations(session_id: str, messages: list[HistoryMessage]) -> None:
    """Fold/tool annotations carry only ids + token counts; attach the model-facing summary text.

    Lets the main (uncompacted) view show, inline and on demand, exactly what the model sees for a
    folded run (the node summary) or a compacted tool output (the shortened return).
    """
    if not any(m.compaction for m in messages):
        return

    tree = server._engine.session_mgr.load_compaction(session_id)
    nodes = {n.id: n for n in tree.nodes}
    # Folds roll: the model sees only the newest summary, for every folded event alike.
    newest = tree.nodes[-1] if tree.nodes else None
    model_tool_text: dict[str, str] = {}
    for msg in server._engine.session_mgr.load_history(session_id):
        if not isinstance(msg, ModelRequest):
            continue
        for part in msg.parts:
            if isinstance(part, ToolReturnPart) and part.tool_call_id and tool_return_is_compacted(part):
                model_tool_text[part.tool_call_id] = (
                    part.content if isinstance(part.content, str) else str(part.content)
                )

    for m in messages:
        if not m.compaction:
            continue
        ann = dict(m.compaction)
        node_id = ann.get("folded_into")
        if isinstance(node_id, str) and node_id in nodes and newest is not None:
            ann |= {
                "folded_into": newest.id,
                "summary": newest.summary,
                "orig_tokens": newest.orig_tokens,
                "summary_tokens": newest.summary_tokens,
            }
        tool_key = m.model_tool_call_id or m.tool_id
        if m.role == "tool_result" and isinstance(tool_key, str) and (text := model_tool_text.get(tool_key)):
            ann.setdefault("model_text", text)
        m.compaction = ann


@router.get("/sessions/{session_id}/llm-contexts/{role}", response_model=LlmContext | None)
async def get_llm_context(
    session_id: str,
    role: DebugRole,
    user: Annotated[UserIdentity, Depends(require(Scope.history, Access.read))],
) -> LlmContext | None:
    """The latest LLM context of *role* in the session, for the debug view; null before its first request."""
    owned_session_state(session_id, user)
    return server._engine.session_mgr.load_llm_context(session_id, role)


@router.get("/sessions/{session_id}/llm-requests", response_model=list[LlmRequestRecord])
async def list_llm_requests(
    session_id: str,
    user: Annotated[UserIdentity, Depends(require(Scope.history, Access.read))],
    role: DebugRole | None = None,
) -> list[LlmRequestRecord]:
    """The session's recorded LLM requests in order, optionally of one *role*, for the debug view's timeline."""
    owned_session_state(session_id, user)
    records = server._engine.session_mgr.load_llm_request_log(session_id).records
    return [r for r in records if role is None or r.source == role]


@router.get("/sessions/{session_id}/turns", response_model=list[TurnSummary])
async def list_turns(
    session_id: str,
    user: Annotated[UserIdentity, Depends(require(Scope.history, Access.read))],
) -> list[TurnSummary]:
    """The session's turns that have a timeline, oldest first, the running one included."""
    owned_session_state(session_id, user)
    return session_turns(server._engine.session_mgr, session_id, server._engine.get_active(session_id))


@router.get("/sessions/{session_id}/turns/{turn_id}/timeline", response_model=TurnTimeline)
async def get_turn_timeline(
    session_id: str,
    turn_id: str,
    user: Annotated[UserIdentity, Depends(require(Scope.history, Access.read))],
) -> TurnTimeline:
    """One turn's spans with its LLM requests joined in, for the debug view's timeline tab."""
    owned_session_state(session_id, user)
    timeline = turn_timeline(server._engine.session_mgr, session_id, turn_id, server._engine.get_active(session_id))
    if timeline is None:
        raise HTTPException(status_code=404, detail="Turn not found")
    return timeline


def _history_from_messages(session_id: str) -> list[HistoryMessage]:
    """Fallback: build history from Pydantic AI messages for sessions without events."""
    raw_messages = server._engine.session_mgr.load_history(session_id)
    result: list[HistoryMessage] = []
    for msg in raw_messages:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    result.append(HistoryMessage(role="user", content=part.content))
        elif isinstance(msg, ModelResponse):
            for part in msg.parts:
                if isinstance(part, ToolCallPart):
                    args = normalize_tool_call_args(part.tool_name, part.args) if isinstance(part.args, dict) else {}
                    result.append(
                        HistoryMessage(
                            role="tool_call",
                            content="",
                            tool=part.tool_name,
                            args=args,
                        )
                    )
                elif isinstance(part, TextPart):
                    result.append(HistoryMessage(role="assistant", content=part.content))
                elif isinstance(part, ThinkingPart) and part.content:
                    result.append(HistoryMessage(role="thinking", content=part.content))
    return result

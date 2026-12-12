from __future__ import annotations

import contextlib
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from loguru import logger

from ..models.git import LeftOutPaths
from ..models.session import SessionBudget, TurnTrigger
from ..models.tooling import ToolResult, normalize_tool_call_args
from ..security.context import ApprovalSource, ApprovalVerdict
from ..session.types import ActiveSession
from ..spans import SpanNotice
from ..usage import LlmContextStatus, LlmRequestState, LlmSource
from ..ws_models import (
    ApprovalRequest,
    Cancelled,
    CredentialApprovalRequest,
    DomainAccessApprovalRequest,
    Done,
    ErrorMessage,
    FinalStatus,
    GitPushApprovalRequest,
    LlmActivity,
    LlmActivityUpdate,
    LlmContextUpdate,
    QueuedMessage,
    QueueUpdate,
    ServerEnvelope,
    SessionTitleUpdate,
    SpanUpdate,
    StatusUpdate,
    ThinkingChunk,
    TokenChunk,
    ToolCallInfo,
    ToolCallStream,
    ToolResultInfo,
    TurnUsage,
    UserMessageNotification,
    VisibilityChanged,
)
from .auth import AuthContext, verify_ws_context
from .notifications import _set_notification_presence
from .state import server_module

server = server_module()

router = APIRouter()


async def _send(ws: WebSocket, msg: ServerEnvelope) -> None:
    await ws.send_json(msg.model_dump(mode="json"))


def _llm_activity_payload(activity: LlmRequestState | None) -> LlmActivity | None:
    if activity is None:
        return None
    return LlmActivity(
        request_id=activity.request_id,
        source=activity.source,
        model=activity.model_name,
        phase=activity.phase,
        started_at=activity.started_at,
        first_thinking_at=activity.first_thinking_at,
        last_thinking_at=activity.last_thinking_at,
        first_text_at=activity.first_text_at,
        tool_name=activity.tool_name,
        streamed_chars=activity.streamed_chars,
    )


class WebSocketSubscriber:
    """Thin adapter: forwards ``SessionEngine`` events to a WebSocket."""

    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws
        # Live messages wait here during the connect handshake: sent before its snapshot of the running
        # request's stream, a chunk the snapshot does not hold would be overwritten by it.
        self._held_back: list[ServerEnvelope] | None = None

    async def _safe_send(self, msg: ServerEnvelope) -> None:
        if self._held_back is not None:
            self._held_back.append(msg)
            return
        try:
            await _send(self._ws, msg)
        except Exception as exc:
            logger.warning(f"WebSocket send failed: {exc}")

    def begin_handshake(self, active: ActiveSession) -> list[ServerEnvelope]:
        """Hold live messages back and return what the running model request has streamed so far.

        Not a coroutine, and called right after subscribing with no await in between: the snapshot is then
        exactly what the socket has not been sent, and the first live chunk after it continues where it ends.
        """
        self._held_back = []
        stream = active.live_stream
        snapshot: list[ServerEnvelope] = []
        if stream.text:
            snapshot.append(TokenChunk(content=stream.text, replayed=True))
        # Thinking that is still the open bubble came after the text, if there is any.
        if thinking := active.llm_request_thinking.get(stream.open_thinking_request_id or ""):
            snapshot.append(ThinkingChunk(content=thinking, replayed=True))
        snapshot.extend(stream.open_call_messages())
        return snapshot

    async def finish_handshake(self, snapshot: list[ServerEnvelope]) -> None:
        """Send *snapshot*, then the live messages that came since `begin_handshake`, and stop holding back."""
        held_back = self._held_back
        assert held_back is not None, "finish_handshake follows begin_handshake"
        try:
            for msg in snapshot:
                await _send(self._ws, msg)
            # Messages keep arriving while these are sent; the loop ends with none left and no await after it.
            while held_back:
                await _send(self._ws, held_back.pop(0))
        except Exception as exc:
            logger.warning(f"WebSocket send failed: {exc}")
        finally:
            self._held_back = None

    async def on_queue(self, messages: list[QueuedMessage]) -> None:
        await self._safe_send(QueueUpdate(messages=messages))

    async def on_user_message(
        self,
        content: str,
        *,
        turn_id: str,
        attachments: list[Any] | None = None,
        trigger: TurnTrigger | None = None,
    ) -> None:
        await self._safe_send(
            UserMessageNotification(
                content=content, turn_id=turn_id, attachments=list(attachments or []), trigger=trigger
            )
        )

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
    ) -> None:
        await self._safe_send(
            ToolCallInfo(
                tool=tool,
                args=normalize_tool_call_args(tool, args),
                detail=detail,
                approval_source=approval_source,
                approval_verdict=approval_verdict,
                approval_explanation=approval_explanation,
                approval_comment=approval_comment,
                tool_id=tool_id,
                parent_tool_id=parent_tool_id,
                tool_call_id=tool_call_id,
            )
        )

    async def on_tool_result(self, result: ToolResult) -> None:
        await self._safe_send(
            ToolResultInfo(
                tool=result.tool,
                result=result.output,
                exit_code=result.exit_code,
                tool_id=result.tool_id,
                tool_call_id=result.model_tool_call_id,
                files=list(result.files) or None,
                streams=result.streams,
                skill_icon=result.skill_icon,
                duration_ms=result.duration_ms,
            )
        )

    async def on_tool_call_stream(self, msg: ToolCallStream) -> None:
        await self._safe_send(msg)

    async def on_token(self, content: str) -> None:
        await self._safe_send(TokenChunk(content=content))

    async def on_thinking_token(self, content: str) -> None:
        await self._safe_send(ThinkingChunk(content=content))

    async def on_llm_activity(self, activity: LlmRequestState | None) -> None:
        await self._safe_send(LlmActivityUpdate(activity=_llm_activity_payload(activity)))

    async def on_llm_context(self, role: LlmSource, request_id: str, status: LlmContextStatus) -> None:
        await self._safe_send(LlmContextUpdate(role=role, request_id=request_id, status=status))

    async def on_span(self, notice: SpanNotice) -> None:
        await self._safe_send(SpanUpdate(**notice.model_dump()))

    async def on_status(
        self,
        *,
        agent_running: bool,
        usage: TurnUsage | None,
        llm_activity: LlmRequestState | None,
        budget: SessionBudget,
    ) -> None:
        await self._safe_send(
            StatusUpdate(
                agent_running=agent_running,
                usage=usage,
                llm_activity=_llm_activity_payload(llm_activity),
                budget=budget,
            )
        )

    async def on_done(
        self,
        content: str,
        usage: TurnUsage,
        *,
        turn_id: str,
        thinking: str | None = None,
        final_status: FinalStatus | None = None,
    ) -> None:
        await self._safe_send(
            Done(content=content, thinking=thinking, usage=usage, final_status=final_status, turn_id=turn_id)
        )

    async def on_error(self, detail: str, *, turn_id: str | None = None, traceback: str | None = None) -> None:
        await self._safe_send(
            ErrorMessage(detail=detail, turn_terminal=turn_id is not None, turn_id=turn_id, traceback=traceback)
        )

    async def on_cancelled(self, *, turn_id: str) -> None:
        await self._safe_send(Cancelled(turn_id=turn_id))

    async def on_approval_request(self, req: ApprovalRequest) -> None:
        await self._safe_send(req)

    async def on_domain_access_approval_request(self, request_id: str, domain: str, command: str) -> None:
        await self._safe_send(DomainAccessApprovalRequest(request_id=request_id, domain=domain, command=command))

    async def on_git_push_approval_request(
        self,
        request_id: str,
        ref: str,
        explanation: str,
        changed_files: list[str],
        changed_files_left_out: list[LeftOutPaths],
    ) -> None:
        await self._safe_send(
            GitPushApprovalRequest(
                request_id=request_id,
                ref=ref,
                explanation=explanation,
                changed_files=changed_files,
                changed_files_left_out=changed_files_left_out,
            )
        )

    async def on_title_update(self, title: str, usage: TurnUsage | None = None) -> None:
        await self._safe_send(SessionTitleUpdate(title=title, usage=usage))

    async def on_visibility_changed(self, change: VisibilityChanged) -> None:
        await self._safe_send(change)

    async def on_domain_info(
        self,
        domain: str,
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
    ) -> None:
        await self._safe_send(
            ToolCallInfo(
                tool="proxy_domain",
                args={"domain": domain},
                detail=detail,
                approval_source=approval_source,
                approval_verdict=approval_verdict,
                approval_explanation=approval_explanation,
                tool_id=tool_id,
                parent_tool_id=parent_tool_id,
            )
        )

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
    ) -> None:
        await self._safe_send(
            ToolCallInfo(
                tool="git_push",
                args={"ref": ref, "decision": decision},
                detail=detail,
                approval_source=approval_source,
                approval_verdict=approval_verdict,
                approval_explanation=approval_explanation,
                approval_comment=approval_comment,
                tool_id=tool_id,
                parent_tool_id=parent_tool_id,
            )
        )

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
    ) -> None:
        await self._safe_send(
            ToolCallInfo(
                tool="credential_access",
                args={"vault_path": vault_path, "name": name},
                detail=detail,
                approval_source=approval_source,
                approval_verdict=approval_verdict,
                approval_explanation=approval_explanation,
                tool_id=tool_id,
                parent_tool_id=parent_tool_id,
            )
        )

    async def on_credential_approval_request(
        self,
        request_id: str,
        vault_paths: list[str],
        names: list[str],
        descriptions: list[str],
        domains: list[str],
        explanation: str,
    ) -> None:
        await self._safe_send(
            CredentialApprovalRequest(
                request_id=request_id,
                vault_paths=vault_paths,
                names=names,
                descriptions=descriptions,
                domains=domains,
                explanation=explanation,
            )
        )


async def _send_session_state(websocket: WebSocket, session_id: str, active: ActiveSession) -> None:
    """The first part of the connect handshake: what a client needs to show the session as it is right now."""
    agent_running = active.agent_task is not None and not active.agent_task.done()
    usage = server._engine._turn_usage_payload(active)
    with contextlib.suppress(Exception):
        await _send(
            websocket,
            StatusUpdate(
                agent_running=agent_running,
                usage=usage,
                llm_activity=_llm_activity_payload(active.llm_request_state if agent_running else None),
                budget=active.state.budget,
            ),
        )

    queue = server._engine.session_mgr.load_queue(session_id)
    with contextlib.suppress(Exception):
        await _send(websocket, QueueUpdate(messages=queue))

    # The steps the running turn is in, so a client that joins mid-turn names them on their tool cards.
    if agent_running and (trace := active.turn_trace) is not None:
        for notice in trace.running_notices():
            with contextlib.suppress(Exception):
                await _send(websocket, SpanUpdate(**notice.model_dump(), replayed=True))

    for pa in list(active.pending_approval_requests):
        with contextlib.suppress(Exception):
            await _send(websocket, ApprovalRequest.model_validate(pa))
    for pp in list(active.pending_escalations):
        with contextlib.suppress(Exception):
            if pp.get("kind") == "git_push":
                await _send(
                    websocket,
                    GitPushApprovalRequest(
                        request_id=pp["request_id"],
                        ref=pp.get("ref", ""),
                        explanation=pp.get("explanation", ""),
                        changed_files=pp.get("changed_files", []),
                        changed_files_left_out=pp["changed_files_left_out"],
                    ),
                )
            elif pp.get("kind") == "credential_access":
                await _send(
                    websocket,
                    CredentialApprovalRequest(
                        request_id=pp["request_id"],
                        vault_paths=pp.get("vault_paths", []),
                        names=pp.get("names", []),
                        descriptions=pp.get("descriptions", []),
                        domains=pp["domains"],
                        explanation=pp.get("explanation", ""),
                    ),
                )
            else:
                await _send(
                    websocket,
                    DomainAccessApprovalRequest(
                        request_id=pp["request_id"],
                        domain=pp.get("domain", ""),
                        command=pp.get("command", ""),
                    ),
                )


@router.websocket("/chat/{session_id}")
async def chat_ws(
    websocket: WebSocket,
    session_id: str,
    ctx: Annotated[AuthContext, Depends(verify_ws_context)],
    client_id: Annotated[str | None, Query()] = None,
    observe: Annotated[bool, Query()] = False,
) -> None:
    current_state = server._engine.session_mgr.load_state(session_id)
    if current_state is None or not server._engine.session_mgr.is_owned_by(session_id, ctx.identity.username):
        logger.warning(f"WebSocket rejected — session {session_id} not found")
        await websocket.close(code=4004, reason="Session not found")
        return

    await websocket.accept()
    logger.info(f"WebSocket connected for session {session_id}")

    # Presence keeps push notifications from the user, so only the user reading along registers it: a browser
    # session that is not an observer (the debug view shows no approvals). An API key that follows the stream
    # (a script, a bot) is not the user watching and must not silence their notifications.
    reads_along = ctx.grants is None and not observe
    ws_source_id = ((client_id.strip() if client_id else "") or f"ws:{uuid.uuid4().hex}") if reads_along else None
    if ws_source_id is not None:
        await _set_notification_presence(
            session_id=session_id,
            source_id=ws_source_id,
            focus_state="visible",
        )

    sub = WebSocketSubscriber(websocket)
    active = server._engine.subscribe(session_id, sub)
    live_stream = sub.begin_handshake(active)
    try:
        await _send_session_state(websocket, session_id, active)
        await sub.finish_handshake(live_stream)
        # The socket only sends: actions go over REST. Anything a client sends ends the connection.
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            logger.info(f"Client disconnected from session {session_id} (code={message.get('code')})")
        else:
            await websocket.close(code=1003, reason="This socket only sends; use the REST API for actions")
    except WebSocketDisconnect as exc:
        logger.info(f"Client disconnected from session {session_id} (code={exc.code})")
    except Exception as exc:
        logger.exception(f"Unexpected WebSocket error in session {session_id}: {exc}")
        with contextlib.suppress(Exception):
            await websocket.close(code=1011)
    finally:
        if ws_source_id is not None:
            server._notification_presence.remove_presence(session_id=session_id, source_id=ws_source_id)
        server._engine.unsubscribe(session_id, sub)
        logger.debug(f"WebSocket cleanup for session {session_id}")

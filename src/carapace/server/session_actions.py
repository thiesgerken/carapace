"""What a client does to a session over REST: send, cancel, answer approvals, rewind, retitle, compact.

Each route calls the one engine method behind the action; the engine's refusals become 4xx answers.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, StringConstraints

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..models.compaction import CompactionReport, UncompactionReport
from ..models.session import SessionVisibility
from ..session.compaction_engine import CompactionError
from ..session.errors import SessionConflictError, UnknownTargetError
from ..ws_models import Attachment, EscalationDecision, MessageQueued, MessageStarted, TurnMessage
from .auth import owned_session_state, require
from .sessions import SessionInfo, session_info
from .state import server_module

server = server_module()

router = APIRouter()

_Writer = Annotated[UserIdentity, Depends(require(Scope.sessions, Access.write))]


def uploaded_attachments(attachments: list[Attachment]) -> list[Attachment]:
    """The attachments whose path the upload endpoint could have produced (under /tmp).

    Clients echo the paths back, so anything pointing elsewhere is dropped.
    """
    return [a for a in attachments if a.path.startswith("/tmp/")]


@contextmanager
def _refusals_as_http() -> Generator[None]:
    try:
        yield
    except SessionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except UnknownTargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class MessageRequest(BaseModel):
    content: str = ""
    attachments: list[Attachment] = []
    # Queue the message, then stop the running turn: its end starts the next turn from the queue.
    interrupt: bool = False


class TurnStarted(BaseModel):
    """The turn a request started. It runs on: poll ``GET /sessions/{id}`` until ``status.running`` is false."""

    turn_id: str


@router.post("/sessions/{session_id}/messages", status_code=202)
async def send_message(
    session_id: str, body: MessageRequest, user: _Writer
) -> Annotated[MessageStarted | MessageQueued, Field(discriminator="outcome")]:
    """Send the user's message: it starts a turn, together with whatever waits in the queue, when the session is
    idle, and joins the queue while a turn runs or the history is being compacted. Text is sent as is: a leading
    ``/`` is no command."""
    owned_session_state(session_id, user)
    content = body.content.strip()
    attachments = uploaded_attachments(body.attachments)
    if not content and not attachments:
        raise HTTPException(status_code=422, detail="A message needs content or an attachment")
    with _refusals_as_http():
        return await server._engine.send_message(
            session_id, TurnMessage(content=content, attachments=attachments), interrupt=body.interrupt
        )


@router.delete("/sessions/{session_id}/queue/{queued_message_id}", response_model_exclude={"run_context", "run_id"})
async def recall_queued_message(session_id: str, queued_message_id: str, user: _Writer) -> TurnMessage:
    """Take a message back out of the queue and answer it; ``409`` when a turn (or another client) took it first."""
    owned_session_state(session_id, user)
    with _refusals_as_http():
        return server._engine.recall_queued_message(session_id, queued_message_id)


@router.post("/sessions/{session_id}/queue/{queued_message_id}/send-now", status_code=204)
async def send_queued_message_now(session_id: str, queued_message_id: str, user: _Writer) -> Response:
    """Hand a queued message to the running turn at its next model call, or start a turn with the whole queue in
    an idle session; ``409`` when it is no longer queued."""
    owned_session_state(session_id, user)
    with _refusals_as_http():
        await server._engine.send_queued_message_now(session_id, queued_message_id)
    return Response(status_code=204)


@router.post("/sessions/{session_id}/cancel", status_code=204)
async def cancel_turn(session_id: str, user: _Writer) -> Response:
    owned_session_state(session_id, user)
    with _refusals_as_http():
        await server._engine.submit_cancel(session_id)
    return Response(status_code=204)


class ApprovalAnswer(BaseModel):
    decision: EscalationDecision
    # Why, for the agent: it reads the message with the decision.
    message: str | None = None


@router.post("/sessions/{session_id}/approvals/{request_id}", status_code=204)
async def answer_approval(
    session_id: str,
    request_id: str,
    body: ApprovalAnswer,
    user: Annotated[UserIdentity, Depends(require(Scope.sessions, Access.approve))],
) -> Response:
    """Answer an open approval or escalation request, by the ``id`` that ``GET …/pending-approvals`` lists."""
    owned_session_state(session_id, user)
    with _refusals_as_http():
        await server._engine.answer_request(
            session_id, request_id, allowed=body.decision == "allow", message=body.message
        )
    return Response(status_code=204)


@router.post("/sessions/{session_id}/retry", status_code=202)
async def retry_latest_turn(session_id: str, user: _Writer) -> TurnStarted:
    """Drop the latest completed turn and run all its user messages again, followed by whatever waits in the queue."""
    owned_session_state(session_id, user)
    with _refusals_as_http():
        turn_id = await server._engine.retry_latest_turn(session_id)
    return TurnStarted(turn_id=turn_id)


class ResetRequest(BaseModel):
    # The event to keep as the conversation's last: a user prompt, an assistant answer or a turn's error.
    event_index: int


@router.post("/sessions/{session_id}/reset", status_code=204)
async def reset_to_turn(session_id: str, body: ResetRequest, user: _Writer) -> Response:
    owned_session_state(session_id, user)
    with _refusals_as_http():
        await server._engine.reset_to_turn(session_id, body.event_index)
    return Response(status_code=204)


class VisibilityRequest(BaseModel):
    visibility: SessionVisibility


@router.post("/sessions/{session_id}/visibility")
async def move_session(session_id: str, body: VisibilityRequest, user: _Writer) -> SessionInfo:
    """Bring the session to the foreground or send it to the background, with an event line in the conversation."""
    owned_session_state(session_id, user)
    await server._engine.set_visibility(session_id, body.visibility, actor="user")
    return session_info(owned_session_state(session_id, user))


@router.post("/sessions/{session_id}/title/generate")
async def generate_title(session_id: str, user: _Writer) -> SessionInfo:
    """Title the session from its conversation with the title model."""
    owned_session_state(session_id, user)
    if not await server._engine.generate_session_title(session_id):
        raise HTTPException(
            status_code=409, detail="Could not generate a title (no eligible messages yet, or generation failed)"
        )
    return session_info(owned_session_state(session_id, user))


class CompactionRequest(BaseModel):
    # What the summaries should keep in particular.
    focus: Annotated[str, StringConstraints(strip_whitespace=True)] | None = None


@router.post("/sessions/{session_id}/compaction")
async def compact_session(session_id: str, user: _Writer, body: CompactionRequest | None = None) -> CompactionReport:
    """Compact the conversation now: drop thinking, fold old turns, summarize tool outputs."""
    owned_session_state(session_id, user)
    with _refusals_as_http():
        try:
            return await server._engine.compact(session_id, focus=(body.focus or None) if body else None)
        except CompactionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.delete("/sessions/{session_id}/compaction")
async def uncompact_session(session_id: str, user: _Writer) -> UncompactionReport:
    """Undo all compaction: rebuild the history from the event transcript (a debug aid, loses thinking)."""
    owned_session_state(session_id, user)
    with _refusals_as_http():
        return await server._engine.uncompact(session_id)

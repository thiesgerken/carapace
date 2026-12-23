"""Agent-turn execution helpers for SessionEngine.

This module contains the mechanics of running a single turn: approval flow,
token/thinking streaming, turn finalization, and history truncation after
failures. It does not own the full session lifecycle; instead it operates
against the host surface provided by session.engine.
"""

from __future__ import annotations

import asyncio
import secrets
import sys
import time
import traceback
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, Protocol

from loguru import logger
from pydantic_ai import ToolDenied
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.providers.openai_codex import CredentialsRefreshError
from pydantic_ai.usage import UsageLimits

from ..agent.deps import Deps
from ..agent.history_compaction import HistoryCompactor
from ..codex_auth import CODEX_RECONNECT_MESSAGE, CodexNotConnectedError, CodexUnavailableError
from ..llm import DisabledModelError, ProviderCompaction
from ..models.config import Config
from ..models.session import ModelType
from ..models.tooling import ToolCallCallback, ToolResult
from ..notifications.router import NotificationRouter, TurnOutcomeKind, build_turn_outcome_notification_id
from ..sandbox.manager import SandboxManager
from ..sandbox.runtime import SandboxDiedError
from ..security.context import (
    ApprovalSource,
    ApprovalVerdict,
    UserMessageEntry,
    format_denial_message,
    normalize_optional_message,
)
from ..spans import Span, SpanNotice, TurnTrace, attach, span
from ..usage import (
    BudgetGauge,
    SessionBudgetExceededError,
    aggregate_turn_generation,
)
from ..ws_models import ApprovalRequest, ApprovalResponse, FinalStatus, ToolCallStream, TurnMessage, TurnUsage
from .attachments import augment_prompt
from .compaction import is_fold_message
from .compaction_engine import history_with_cut_off_turn
from .live_stream import LiveStream
from .manager import SessionManager
from .open_approvals import closing_events_for_open_approvals
from .transcript import awaits_tool_result, completed_event_turns, is_turn_terminal_event, turn_start_indexes
from .types import TURN_FAILED, TURN_INTERRUPTED, ActiveSession, RunningToolCall, TurnEnd, TurnExecutionResult

_TURN_CANCELLED_TOOL_MESSAGE = "Tool call was canceled because the turn ended before it completed."
TURN_INTERRUPTED_MESSAGE = "The previous turn was interrupted before completion."
# Both the user and the agent read these.
SERVER_RESTARTED_MESSAGE = "The server restarted during this turn and ended it before completion."
_SERVER_RESTARTED_TOOL_MESSAGE = (
    "The server restarted while this call was running. It may have taken effect, fully or in part: check before you "
    "repeat it."
)
_SERVER_RESTARTED_REVIEW_MESSAGE = "The server restarted before the review ended."


def _error_summary(exc: Exception) -> str:
    # Only the first line, capped: it lands in the model history, which is re-sent with every later
    # request, and the full message may carry server internals (the traceback goes to the UI only).
    first_line = str(exc).splitlines()[0][:200] if str(exc) else ""
    return f"{type(exc).__name__}: {first_line}"


def _settle_review(event: dict[str, Any]) -> dict[str, Any]:
    """A boundary row the sentinel was still reviewing: ended by the restart, with a denial nobody decided on (the
    request that asked got no answer)."""
    if not (
        event.get("role") == "tool_call"
        and event.get("approval_source") == "sentinel"
        and event.get("approval_verdict") is None
    ):
        return event
    return {
        **event,
        "detail": f"[not reviewed] {_SERVER_RESTARTED_REVIEW_MESSAGE}",
        "approval_source": "unknown",
        "approval_verdict": "deny",
        "approval_explanation": _SERVER_RESTARTED_REVIEW_MESSAGE,
    }


def _saved_since(history: list[ModelMessage], turn_started_at: datetime) -> bool:
    """Whether *history* was already saved with the turn that started then: the server died right after."""
    return any(
        isinstance(part, UserPromptPart) and not is_fold_message(message) and part.timestamp >= turn_started_at
        for message in history
        for part in message.parts
    )


def _truncate_for_log(text: str, limit: int = 160) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3] + "..."


def _summarize_tool_args_for_log(args: dict[str, Any]) -> str:
    parts: list[str] = []
    for index, key in enumerate(sorted(args)):
        if index >= 4:
            parts.append("...")
            break
        value = args[key]
        if key == "command" and isinstance(value, str):
            parts.append(f"command={_truncate_for_log(value, 100)}")
        else:
            parts.append(f"{key}={_truncate_for_log(str(value), 60)}")
    return ", ".join(parts) if parts else "-"


def _summarize_tool_result_for_log(result: ToolResult) -> str:
    if not result.output:
        return "(no output)"
    output = result.output if isinstance(result.output, str) else str(result.output)
    first_line = output.splitlines()[0] if output.splitlines() else output
    return _truncate_for_log(first_line, 140)


def _engine_module() -> Any:
    module = sys.modules.get("carapace.session.engine")
    if module is None:
        raise RuntimeError("carapace.session.engine is not loaded")
    return module


# Ends the last starting message of a turn with a run in a background session, so the agent does not talk into
# the void.
BACKGROUND_NOTE = (
    "\n\n[This session runs in the background: the user sees nothing you write here. If they need to see or"
    " answer something, bring the session forward with move_session and a short reason.]"
)


class SessionTurnHost(Protocol):
    """Minimal engine surface required by SessionTurnMixin.

    Kept in this module on purpose so the turn-runner contract stays close to
    the code that consumes it, without introducing another session submodule.
    """

    _config: Config
    _session_mgr: SessionManager
    _sandbox_mgr: SandboxManager
    _notification_router: NotificationRouter | None

    def _session_changed(self, session_id: str) -> None: ...

    def model_id(self, active: ActiveSession, role: ModelType) -> str: ...

    def _queue_changed(self, active: ActiveSession) -> None: ...

    async def request_opened(self, active: ActiveSession) -> None: ...

    async def requests_closed(self, active: ActiveSession) -> None: ...

    def _record_reply(self, session_id: str) -> None: ...

    async def _broadcast(
        self,
        active: ActiveSession,
        method: str,
        *args: Any,
        **kwargs: Any,
    ) -> None: ...

    def _build_deps(
        self,
        active: ActiveSession,
        *,
        tool_call_callback: ToolCallCallback | None = None,
        tool_result_callback: Callable[[ToolResult], None] | None = None,
        compact_history: HistoryCompactor | None = None,
        hand_over_messages: Callable[[], list[str]] | None = None,
    ) -> Deps: ...

    def _ensure_memory_snapshot(self, active: ActiveSession) -> None: ...

    async def _ensure_skill_catalog(self, active: ActiveSession) -> None: ...

    async def compact_during_run(
        self, active: ActiveSession, messages: list[ModelMessage]
    ) -> list[ModelMessage] | None: ...

    async def compact_after_provider_miss(
        self, active: ActiveSession, messages: list[ModelMessage]
    ) -> list[ModelMessage] | None: ...

    def agent_provider_compaction(self, active: ActiveSession) -> ProviderCompaction | None: ...

    async def history_for_agent_model(
        self, active: ActiveSession, history: list[ModelMessage]
    ) -> list[ModelMessage]: ...

    def _record_tool_call_event(
        self,
        session_id: str,
        *,
        tool: str,
        args: dict[str, Any],
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        approval_comment: str | None = None,
        parent_tool_id: str | None = None,
        model_tool_call_id: str | None = None,
        update_tool_id: str | None = None,
    ) -> str: ...

    def llm_request_recording(self, active: ActiveSession) -> AbstractContextManager[Any, bool | None]: ...

    def _assert_llm_budget_available(self, active: ActiveSession) -> None: ...

    def _remaining_usage_limits(self, active: ActiveSession) -> UsageLimits: ...

    def _agent_request_limit_message(self, active: ActiveSession, error: UsageLimitExceeded) -> str | None: ...

    def _budget_gauges(self, active: ActiveSession) -> list[BudgetGauge]: ...

    def _turn_usage_payload(self, active: ActiveSession) -> TurnUsage | None: ...

    async def _clear_llm_request_state(self, active: ActiveSession) -> None: ...

    async def _broadcast_status(self, active: ActiveSession, *, agent_running: bool) -> None: ...

    async def _generate_title(
        self,
        active: ActiveSession,
        events: list[dict[str, Any]],
        *,
        track_activity: bool = True,
        previous_title: str | None = None,
    ) -> str: ...


class SessionTurnMixin(SessionTurnHost):
    """Turn runner mixed into SessionEngine.

    The mixin keeps the turn lifecycle cohesive in one place while delegating
    storage, sandbox, and broadcast concerns back to the engine host.
    """

    async def _run_turn(
        self, active: ActiveSession, messages: list[TurnMessage], *, turn_id: str, turn_event_start: int
    ) -> TurnEnd:
        """Execute a single agent turn on *messages*, whose user events start at *turn_event_start*, timed as the
        root span of its timeline; returns how it ended."""
        session_id = active.state.session_id
        trace = TurnTrace(turn_id, on_change=partial(self._broadcast_span, active))
        root = trace.start("turn", "turn", parent_id=None, attrs={"prompt": _truncate_for_log(messages[0].content, 60)})
        active.turn_trace = trace
        active.asked_for_attention = False
        self._session_changed(session_id)
        end = TURN_FAILED
        try:
            with attach(trace, root.span_id):
                end = await self._run_turn_steps(active, messages, turn_id=turn_id, turn_event_start=turn_event_start)
        except asyncio.CancelledError:
            end = TURN_INTERRUPTED
            raise
        finally:
            trace.end(root, end.status)
            self._session_mgr.save_turn_spans(session_id, turn_id, trace.close())
            active.turn_trace = None
            # Every turn ends in a reply: the answer, or the error or interruption that stopped it.
            self._record_reply(session_id)
            self._session_changed(session_id)
        return end

    def _broadcast_span(self, active: ActiveSession, notice: SpanNotice) -> None:
        # Scheduled, not awaited: a span boundary must not wait on slow subscribers.
        self._broadcast_later(active, "on_span", notice)

    def _broadcast_later(self, active: ActiveSession, method: str, *args: Any, **kwargs: Any) -> None:
        """Broadcast from where nothing may wait; the notices go out in the order they were scheduled."""
        self._schedule(active, self._broadcast(active, method, *args, **kwargs))

    def _schedule(self, active: ActiveSession, work: Awaitable[None]) -> None:
        task = asyncio.ensure_future(work)
        active._pending_sends.add(task)
        task.add_done_callback(active._pending_sends.discard)

    async def _run_turn_steps(
        self, active: ActiveSession, messages: list[TurnMessage], *, turn_id: str, turn_event_start: int
    ) -> TurnEnd:
        """Run the turn and finalize it; returns how it ended."""
        session_id = active.state.session_id
        log_prompt = _truncate_for_log(messages[0].content)
        agent_prompts = self._agent_prompts(active, messages)
        latest_messages: list[ModelMessage] | None = None
        # Mark where this turn's LLM-request records begin so the turn's generation stats (tok/s,
        # TTFT, provider token totals) can be aggregated over just this turn's requests.
        turn_record_start = len(active.llm_request_log.records)

        def _set_latest_messages(snapshot: list[Any]) -> None:
            nonlocal latest_messages
            latest_messages = [message for message in snapshot if isinstance(message, (ModelRequest, ModelResponse))]

        def _tool_call_cb(
            tool: str,
            args: dict[str, Any],
            detail: str,
            approval_source: ApprovalSource | None = None,
            approval_verdict: ApprovalVerdict | None = None,
            approval_explanation: str | None = None,
            tool_call_id: str | None = None,
            approval_comment: str | None = None,
        ) -> None:
            # Every call that runs counts; only the autonomy limit reports a call it holds back, as a deny.
            if approval_verdict != "deny":
                budget = active.state.budget
                if budget.tool_calls is not None and active.usage_tracker.tool_calls >= budget.tool_calls:
                    raise SessionBudgetExceededError(self._budget_gauges(active))
                active.usage_tracker.record_tool_call()
            tool_id = self._record_tool_call_event(
                session_id,
                tool=tool,
                args=args,
                detail=detail,
                approval_source=approval_source,
                approval_verdict=approval_verdict,
                approval_explanation=approval_explanation,
                approval_comment=approval_comment,
                model_tool_call_id=tool_call_id,
            )
            # A denied call never returns: its entry would outlive it and catch the result of a later
            # unrecorded call under a reused id such as `call_0`.
            if tool_call_id is not None and approval_verdict != "deny":
                active.running_tool_calls[tool_call_id] = RunningToolCall(tool_id=tool_id, started=time.monotonic())
            logger.info(
                f"Tool call session={session_id} tool={tool} "
                + f"approval={approval_source or '-'}:{approval_verdict or '-'} "
                + f"args={_summarize_tool_args_for_log(args)}"
            )
            task = asyncio.ensure_future(
                self._broadcast(
                    active,
                    "on_tool_call",
                    tool,
                    args,
                    detail,
                    approval_source,
                    approval_verdict,
                    approval_explanation,
                    tool_id,
                    tool_call_id=tool_call_id,
                    approval_comment=approval_comment,
                )
            )
            active._pending_sends.add(task)
            task.add_done_callback(active._pending_sends.discard)

        def _tool_result_cb(tr: ToolResult) -> None:
            # Calls the model makes without a recorded tool call (list_skills) have no tool id.
            call = active.running_tool_calls.pop(tr.model_tool_call_id, None) if tr.model_tool_call_id else None
            if call is not None:
                tr = replace(tr, tool_id=call.tool_id, duration_ms=round((time.monotonic() - call.started) * 1000))
            self._session_mgr.append_events(
                session_id,
                [
                    {
                        "role": "tool_result",
                        "tool": tr.tool,
                        "result": tr.output,
                        "exit_code": tr.exit_code,
                        "tool_id": tr.tool_id,
                        "model_tool_call_id": tr.model_tool_call_id,
                        "files": [f.model_dump() for f in tr.files] if tr.files else None,
                        "streams": tr.streams.model_dump() if tr.streams else None,
                        "skill_icon": tr.skill_icon,
                        "duration_ms": tr.duration_ms,
                    }
                ],
            )
            logger.info(
                f"Tool result session={session_id} tool={tr.tool} exit_code={tr.exit_code} "
                + f"summary={_summarize_tool_result_for_log(tr)}"
            )
            task = asyncio.ensure_future(self._broadcast(active, "on_tool_result", tr))
            active._pending_sends.add(task)
            task.add_done_callback(active._pending_sends.discard)

        async def _compact_history_cb(messages: list[ModelMessage]) -> list[ModelMessage] | None:
            # A model that compacts server-side needs carapace only when its provider skips a compaction.
            server_side = self.agent_provider_compaction(active) is not None
            compact = self.compact_after_provider_miss if server_side else self.compact_during_run
            compacted = await compact(active, messages)
            if compacted is not None:
                # A turn that fails later saves this snapshot: the tree and events already hold the fold.
                _set_latest_messages(compacted)
            return compacted

        async def _assistant_text_cb(text: str) -> None:
            # Intermediate narration (text the model emitted before a tool call or another request). Persist
            # it as a partial assistant event so reload renders it between the tool groups; the turn's final
            # answer is still written once at finalization. ``partial`` keeps turn-boundary detection
            # (reset/fork/compaction) anchored to the final assistant event only.
            self._session_mgr.append_events(
                session_id,
                [{"role": "assistant", "content": text, "partial": True}],
            )

        try:
            async with active.lock:
                active.running_tool_calls.clear()
                with span("turn.prepare", "prepare"):
                    deps, message_history = await self._prepare_turn_execution(
                        active,
                        session_id,
                        messages,
                        turn_id=turn_id,
                        tool_call_callback=_tool_call_cb,
                        tool_result_callback=_tool_result_cb,
                        compact_history=_compact_history_cb,
                    )

                async def _send_approval(req: ApprovalRequest) -> None:
                    await self._send_approval_request(active, session_id, req)

                async def _collect_approvals(
                    pending: set[str],
                ) -> dict[str, bool | ToolDenied]:
                    with span("wait", "approval", reason="approval", calls=len(pending)):
                        return await self._collect_approval_results(active, session_id, pending)

                turn_result = await self._execute_agent_turn(
                    active,
                    agent_prompts,
                    deps,
                    message_history,
                    send_approval_request=_send_approval,
                    collect_approvals=_collect_approvals,
                    on_messages_snapshot=_set_latest_messages,
                    on_assistant_text=_assistant_text_cb,
                )

                await self._finalize_answered_turn(
                    active,
                    session_id,
                    turn_result.messages,
                    turn_result.output,
                    turn_result.thinking,
                    final_status=turn_result.final_status,
                    turn_record_start=turn_record_start,
                    turn_id=turn_id,
                    turn_event_start=turn_event_start,
                    opened_by_user=any(message.trigger is None for message in messages),
                )
            # An agent that reports its task failed answered, but the turn failed all the same.
            return TurnEnd("error" if turn_result.final_status == "warning" else "ok", answered=True)

        except asyncio.CancelledError:
            logger.info(f"Agent turn cancelled for session {session_id}")
            await self._finalize_failed_turn(
                active,
                session_id,
                agent_prompts,
                turn_id=turn_id,
                turn_event_start=turn_event_start,
                latest_messages=latest_messages,
                terminal_message=TURN_INTERRUPTED_MESSAGE,
                save_progress=True,
            )
            await self._broadcast(active, "on_cancelled", turn_id=turn_id)
            return TURN_INTERRUPTED
        except SessionBudgetExceededError as exc:
            logger.info(f"Session budget blocked LLM call for {session_id}: {exc}")
            await self._finalize_failed_turn(
                active,
                session_id,
                agent_prompts,
                turn_id=turn_id,
                turn_event_start=turn_event_start,
                latest_messages=latest_messages,
                terminal_message=str(exc),
                save_progress=True,
            )
            await self._broadcast(active, "on_error", str(exc), turn_id=turn_id)
            return TURN_FAILED
        except (DisabledModelError, CodexNotConnectedError) as exc:
            logger.info(f"Turn blocked by unusable model for {session_id}: {exc}")
            await self._finalize_failed_turn(
                active,
                session_id,
                agent_prompts,
                turn_id=turn_id,
                turn_event_start=turn_event_start,
                latest_messages=latest_messages,
                terminal_message=str(exc),
            )
            await self._broadcast(active, "on_error", str(exc), turn_id=turn_id)
            return TURN_FAILED
        except CredentialsRefreshError as exc:
            logger.warning(f"ChatGPT subscription refresh failed for {session_id} (owner {active.owner}): {exc}")
            message = str(exc) if isinstance(exc, CodexUnavailableError) else CODEX_RECONNECT_MESSAGE
            await self._finalize_failed_turn(
                active,
                session_id,
                agent_prompts,
                turn_id=turn_id,
                turn_event_start=turn_event_start,
                latest_messages=latest_messages,
                terminal_message=message,
            )
            await self._broadcast(active, "on_error", message, turn_id=turn_id)
            return TURN_FAILED
        except UsageLimitExceeded as exc:
            sentinel_evals = active.security.sentinel_eval_count if active.security else 0
            logger.error(
                f"Turn usage-limit failure session={session_id} error={exc} "
                + f"llm_requests={len(active.llm_request_log.records)} "
                + f"sentinel_evals={sentinel_evals} prompt={log_prompt}"
            )
            request_limit_message = self._agent_request_limit_message(active, exc)
            await self._finalize_failed_turn(
                active,
                session_id,
                agent_prompts,
                turn_id=turn_id,
                turn_event_start=turn_event_start,
                latest_messages=latest_messages,
                terminal_message=request_limit_message or "The previous turn failed before completion.",
            )
            await self._broadcast(active, "on_error", request_limit_message or str(exc), turn_id=turn_id)
            return TURN_FAILED
        except SandboxDiedError as exc:
            logger.warning(f"Sandbox died under a command of session {session_id}: {exc}")
            await self._finalize_failed_turn(
                active,
                session_id,
                agent_prompts,
                turn_id=turn_id,
                turn_event_start=turn_event_start,
                latest_messages=latest_messages,
                terminal_message=str(exc),
                pending_tool_message=exc.agent_message,
            )
            await self._broadcast(active, "on_error", str(exc), turn_id=turn_id)
            return TURN_FAILED
        except Exception as exc:
            logger.exception(f"Agent error session={session_id} prompt={log_prompt}")
            summary = _error_summary(exc)
            error_traceback = traceback.format_exc()
            terminal_message = f"The turn stopped on an unexpected error: {summary}"
            await self._finalize_failed_turn(
                active,
                session_id,
                agent_prompts,
                turn_id=turn_id,
                turn_event_start=turn_event_start,
                latest_messages=latest_messages,
                terminal_message=terminal_message,
                # Naming the error keeps the agent from blindly repeating the call when it continues.
                pending_tool_message=f"The turn stopped on an unexpected error before this call completed: {summary}",
                error_traceback=error_traceback,
            )
            await self._broadcast(active, "on_error", terminal_message, turn_id=turn_id, traceback=error_traceback)
            return TURN_FAILED
        finally:
            active.running_tool_calls.clear()
            active.agent_task = None

    def _save_turn_progress(self, session_id: str, active: ActiveSession) -> None:
        self._session_mgr.save_llm_request_log(session_id, active.llm_request_log)

    async def _prepare_turn_execution(
        self,
        active: ActiveSession,
        session_id: str,
        messages: list[TurnMessage],
        *,
        turn_id: str,
        tool_call_callback: ToolCallCallback,
        tool_result_callback: Callable[[ToolResult], None],
        compact_history: HistoryCompactor,
    ) -> tuple[Deps, list[ModelMessage]]:
        fresh = self._session_mgr.resume_session(session_id)
        if fresh:
            active.state = fresh
        # A user message is a human interaction: the agent starts a new autonomous streak.
        active.autonomy.start_over()
        self._ensure_memory_snapshot(active)
        await self._ensure_skill_catalog(active)

        deps = self._build_deps(
            active,
            tool_call_callback=tool_call_callback,
            tool_result_callback=tool_result_callback,
            compact_history=compact_history,
            hand_over_messages=partial(self._hand_over_marked_messages, active, turn_id),
        )

        message_history = await self.history_for_agent_model(active, self._session_mgr.load_history(session_id))
        logger.info(
            f"Turn start session={session_id} model={self.model_id(active, 'agent')} "
            + f"history_messages={len(message_history)} messages={len(messages)} "
            + f"prompt={_truncate_for_log(messages[0].content)}"
        )
        return deps, message_history

    def _record_user_messages(self, active: ActiveSession, messages: list[TurnMessage], turn_id: str) -> int:
        """Write the messages' user events and schedule their notices, with no await: a message that left the
        queue is in the transcript from that moment, whatever stops its turn. Returns the first event's index."""
        # The original text and attachment metadata, not the hidden preamble: the bubble stays clean and a
        # reload rebuilds the chips from the events.
        first = self._session_mgr.append_events(
            active.state.session_id, [message.to_event(turn_id) for message in messages]
        )
        for message in messages:
            self._broadcast_later(
                active,
                "on_user_message",
                message.content,
                turn_id=turn_id,
                attachments=message.attachments,
                trigger=message.trigger,
            )
        return first

    def _agent_prompts(self, active: ActiveSession, messages: list[TurnMessage]) -> list[str]:
        """What the agent gets for a turn's starting messages."""
        # The user's bubbles show only the messages' text; the agent prompts (and history.yaml)
        # get a hidden preamble describing any uploaded files.
        prompts = [augment_prompt(message.content, message.attachments) for message in messages]
        if any(message.trigger is not None for message in messages) and active.state.visibility == "background":
            # On every such turn, at the end of its last starting message: a once-only note would not survive
            # compaction, and in the system prompt it would break the cached prefix.
            prompts[-1] += BACKGROUND_NOTE
        return prompts

    def _close_cancelled_turn(
        self, active: ActiveSession, messages: list[TurnMessage], turn_id: str, first_event: int
    ) -> None:
        """Close a turn cancelled before it could close itself (before it ran, or again while it closed), as a
        stopped one: its messages reach the history, and the tool calls it left open get their results."""
        session_id = active.state.session_id
        events = self._session_mgr.load_events(session_id)
        if any(event.get("turn_id") == turn_id and is_turn_terminal_event(event) for event in events):
            return
        self._save_user_messages_on_failure(
            session_id,
            self._agent_prompts(active, messages),
            turn_id=turn_id,
            turn_event_start=first_event,
            terminal_message=TURN_INTERRUPTED_MESSAGE,
            pending_tool_message=_TURN_CANCELLED_TOOL_MESSAGE,
        )
        self._broadcast_later(active, "on_cancelled", turn_id=turn_id)
        self._record_reply(session_id)
        self._session_changed(session_id)

    def _close_cut_off_turn(self, session_id: str) -> None:
        """End the turn the session's state names as running, which the server's death cut off: in the transcript,
        in the agent's history (rebuilt from the events, which lack only the thinking) and in the session's status."""
        state = self._session_mgr.load_state(session_id)
        assert state is not None and state.running_turn_id is not None, f"Session {session_id} runs no turn"
        idle = state.model_copy(update={"running_turn_id": None})
        events = self._session_mgr.load_events(session_id)
        turn_start = next((i for i, e in enumerate(events) if e.get("turn_id") == state.running_turn_id), None)
        # The process died right after claiming the turn, or right after its end.
        if turn_start is None or any(is_turn_terminal_event(event) for event in events[turn_start:]):
            self._session_mgr.save_state(idle)
            return
        turn = events[turn_start:]
        started_at, cut_off_at = (datetime.fromisoformat(event["timestamp"]) for event in (turn[0], turn[-1]))
        history = self._session_mgr.load_history(session_id)

        # The provider's compaction went with the process; the next request sends the originals, and it compacts anew.
        kept = [_settle_review(event) for event in turn if event.get("role") != "compaction" or event.get("failed")]
        closed = self._complete_cancelled_events(
            [*events[:turn_start], *kept], turn_start, _SERVER_RESTARTED_TOOL_MESSAGE
        )
        closed.append({"role": "error", "content": SERVER_RESTARTED_MESSAGE, "turn_id": state.running_turn_id})
        for event in closed[turn_start + len(kept) :]:
            event["timestamp"] = cut_off_at.isoformat()

        if not _saved_since(history, started_at):
            history = history_with_cut_off_turn(
                history, self._session_mgr.load_compaction(session_id), closed, turn_start
            )
        self._session_mgr.clear_llm_request_state(session_id)
        self._session_mgr.save_cut_off_turn(
            idle,
            events=closed,
            history=history,
            root_span=Span(
                span_id=secrets.token_hex(8),
                parent_id=None,
                kind="turn",
                name="turn",
                started_at=started_at,
                ended_at=cut_off_at,
                status="error",
                attrs={"prompt": _truncate_for_log(turn[0]["content"], 60)},
            ),
            replied_at=datetime.now(tz=UTC),
        )
        logger.warning(f"Closed a turn that a server restart cut off at {cut_off_at}: session={session_id}")

    def _join_turn(self, active: ActiveSession, messages: Sequence[TurnMessage], turn_id: str) -> None:
        """Count *messages* into the running turn *turn_id* and start the runs among them."""
        active.turn_messages += len(messages)
        run_ids = [message.run_id for message in messages if message.run_id is not None]
        self._session_mgr.runs.join(active.state.session_id, turn_id, run_ids, turn_messages=active.turn_messages)

    def _hand_over_marked_messages(self, active: ActiveSession, turn_id: str) -> list[str]:
        """Give the running turn the queued messages marked "send now"; their prompts, for its next request.

        They become user messages of the turn where the agent reads them, after the tool results before.
        Synchronous, so the request takes them in the same step: nothing can stop the turn in between.
        """
        session_id = active.state.session_id
        messages: list[TurnMessage] = [*self._session_mgr.take_send_now(session_id)]
        if not messages:
            return []
        self._queue_changed(active)
        self._record_user_messages(active, messages, turn_id)
        self._join_turn(active, messages, turn_id)
        prompts = [augment_prompt(message.content, message.attachments) for message in messages]
        assert active.security is not None
        for prompt in prompts:
            active.security.append(UserMessageEntry(content=prompt))
        # The user stepped in: the agent starts a new autonomous streak.
        active.autonomy.start_over()
        return prompts

    async def _send_approval_request(
        self,
        active: ActiveSession,
        session_id: str,
        req: ApprovalRequest,
    ) -> None:
        self._session_mgr.append_events(
            session_id,
            [
                {
                    "role": "approval_request",
                    "tool_call_id": req.tool_call_id,
                    "tool": req.tool,
                    "args": req.args,
                    "explanation": req.explanation,
                }
            ],
        )
        active.pending_approval_requests.append(req.model_dump())
        self._session_changed(session_id)
        await self._broadcast(active, "on_approval_request", req)
        await self.request_opened(active)

    def _append_approval_response_events(
        self,
        session_id: str,
        results: dict[str, bool | ToolDenied],
        responses: dict[str, ApprovalResponse],
    ) -> None:
        for tool_call_id, decision in results.items():
            response = responses.get(tool_call_id)
            user_decision = "approved" if decision is True else "denied"
            self._session_mgr.append_events(
                session_id,
                [
                    {
                        "role": "approval_response",
                        "tool_call_id": tool_call_id,
                        "decision": user_decision,
                        "decision_source": "user",
                        "message": normalize_optional_message(response.message) if response is not None else None,
                    }
                ],
            )

    async def _collect_approval_results(
        self,
        active: ActiveSession,
        session_id: str,
        pending: set[str],
    ) -> dict[str, bool | ToolDenied]:
        results: dict[str, bool | ToolDenied] = {}
        responses: dict[str, ApprovalResponse] = {}
        remaining = set(pending)
        while remaining:
            msg = await active.tool_approval_queue.get()
            if msg is None:
                for tool_call_id in remaining:
                    results[tool_call_id] = ToolDenied("Agent cancelled.")
                break
            if msg.tool_call_id in remaining:
                responses[msg.tool_call_id] = msg
                results[msg.tool_call_id] = (
                    True if msg.approved else ToolDenied(format_denial_message("user", msg.message))
                )
                remaining.discard(msg.tool_call_id)
        self._append_approval_response_events(session_id, results, responses)
        active.pending_approval_requests.clear()
        self._session_changed(session_id)
        await self.requests_closed(active)
        return results

    async def _refresh_sandbox_snapshot_after_turn(self, session_id: str) -> None:
        try:
            await self._sandbox_mgr.refresh_sandbox_snapshot(session_id, measure_usage=True)
        except Exception:
            logger.exception(f"Failed to refresh sandbox snapshot after completed turn for session {session_id}")

    async def _execute_agent_turn(
        self,
        active: ActiveSession,
        agent_prompts: list[str],
        deps: Deps,
        message_history: list[ModelMessage],
        *,
        send_approval_request: Callable[[ApprovalRequest], Awaitable[None]],
        collect_approvals: Callable[[set[str]], Awaitable[dict[str, bool | ToolDenied]]],
        on_messages_snapshot: Callable[[list[Any]], None],
        on_assistant_text: Callable[[str], Awaitable[None]],
    ) -> TurnExecutionResult:

        async def _save_narration(text: str) -> None:
            await on_assistant_text(text)
            active.live_stream.text_saved()

        active.live_stream = LiveStream()
        try:
            with self.llm_request_recording(active):
                self._assert_llm_budget_available(active)
                messages, output, thinking, final_status = await _engine_module().run_agent_turn(
                    agent_prompts,
                    deps,
                    message_history,
                    send_approval_request=send_approval_request,
                    collect_approvals=collect_approvals,
                    on_token=partial(self._handle_token_chunk, active),
                    on_thinking_token=partial(self._handle_thinking_token_chunk, active),
                    on_tool_call_stream=partial(self._handle_tool_call_stream, active),
                    on_assistant_text=_save_narration,
                    on_messages_snapshot=lambda snapshot: on_messages_snapshot(snapshot),
                    before_llm_call=lambda: self._assert_llm_budget_available(active),
                    get_usage_limits=lambda: self._remaining_usage_limits(active),
                )
        finally:
            # The turn's end saves or drops what is left, and clients load the history again.
            active.live_stream = LiveStream()
        return TurnExecutionResult(
            messages=messages,
            output=output,
            thinking=thinking,
            final_status=final_status,
        )

    async def _handle_token_chunk(self, active: ActiveSession, chunk: str) -> None:
        active.live_stream.add_text(chunk)
        await self._broadcast(active, "on_token", chunk)

    async def _handle_tool_call_stream(self, active: ActiveSession, msg: ToolCallStream) -> None:
        active.live_stream.track_call(msg)
        await self._broadcast(active, "on_tool_call_stream", msg)

    async def _handle_thinking_token_chunk(self, active: ActiveSession, chunk: str) -> None:
        state = _engine_module().current_llm_request_state()
        if state is not None:
            active.llm_request_thinking[state.request_id] = (
                active.llm_request_thinking.get(state.request_id, "") + chunk
            )
            active.live_stream.add_thinking(state.request_id)
        await self._broadcast(active, "on_thinking_token", chunk)

    def _schedule_title_generation_if_needed(
        self,
        active: ActiveSession,
        session_id: str,
        events: list[dict[str, Any]],
    ) -> None:
        match len(turn_start_indexes(events)):
            case 1:
                previous_title = None
            case 3:
                previous_title = active.state.title
            case _:
                return
        task = asyncio.create_task(
            self._generate_title(active, events, track_activity=False, previous_title=previous_title),
            name=f"title-{session_id}",
        )
        active._pending_sends.add(task)
        task.add_done_callback(active._pending_sends.discard)

    async def _finalize_answered_turn(
        self,
        active: ActiveSession,
        session_id: str,
        messages: list[ModelMessage],
        output: str,
        thinking: str,
        final_status: FinalStatus | None = None,
        turn_record_start: int = 0,
        *,
        turn_id: str,
        turn_event_start: int,
        opened_by_user: bool,
    ) -> None:
        self._close_turn_approvals(active, session_id)
        await self.requests_closed(active)
        self._session_mgr.save_state(active.state)
        self._save_turn_progress(session_id, active)
        await self._refresh_sandbox_snapshot_after_turn(session_id)
        usage_payload = self._turn_usage_payload(active) or TurnUsage()
        # Aggregate this turn's agent requests for the reload tooltip: provider token totals, the
        # turn's TTFT, and generation time summed across requests (tool waits between them excluded,
        # so tok/s reflects decode speed, not tool latency). Live TurnUsage is broadcast, not stored.
        stats = aggregate_turn_generation(active.llm_request_log.records[turn_record_start:])
        assistant_event: dict[str, Any] = {"role": "assistant", "content": output, "turn_id": turn_id}
        if final_status is not None:
            assistant_event["final_status"] = final_status
        if usage_payload.model or stats["input_tokens"] or stats["output_tokens"]:
            assistant_event["usage"] = {
                "model": usage_payload.model,
                "input_tokens": stats["input_tokens"],
                "output_tokens": stats["output_tokens"],
                "ttft_ms": stats["ttft_ms"],
                "generation_ms": stats["generation_ms"],
            }
        # With nothing to wait for in between: a kill would leave an answer that only the agent knows.
        self._session_mgr.save_history(session_id, messages)
        self._session_mgr.append_events(session_id, [assistant_event])
        assistant_event_index = len(self._session_mgr.load_events(session_id)) - 1

        # An attended turn that ends without an answer has nothing to tell the user. A background session tells
        # nobody: its agent brings it forward when it needs the user, and that move notifies. One push per call
        # for attention: a turn whose agent already asked for it ends quietly, unless it failed.
        notification_kind: TurnOutcomeKind
        if not active.state.attributes.unattended:
            notification_kind, title = "attended_turn_completed", "Session Update"
        elif final_status == "warning":
            notification_kind, title = "unattended_turn_failed", "Automation Failed"
        else:
            notification_kind, title = "unattended_turn_completed", "Automation Completed"
        no_answer = not output.strip() and not active.state.attributes.unattended
        quiet = active.state.visibility == "background" or (
            active.asked_for_attention and notification_kind != "unattended_turn_failed"
        )
        if self._notification_router is not None and not no_answer and not quiet:
            delivered = await self._notification_router.dispatch_turn_outcome(
                session_id=session_id,
                assistant_event_index=assistant_event_index,
                # A user wants their own message as context. An automation's prompt is boilerplate, attended
                # or not: its reader wants the answer, past the prompt and the tool calls.
                event_index=turn_event_start if opened_by_user else assistant_event_index,
                kind=notification_kind,
                title=title,
                body=_truncate_for_log(output, 160),
            )
            if delivered.delivered_subscription_ids:
                notif_id = build_turn_outcome_notification_id(session_id, assistant_event_index, notification_kind)
                active.pending_notifications[notif_id] = delivered.delivered_subscription_ids

        if output.startswith("Unexpected agent output type:"):
            await self._broadcast(active, "on_error", output, turn_id=turn_id)
        else:
            logger.info(
                f"Turn done session={session_id} "
                + f"model={usage_payload.model or self.model_id(active, 'agent')} "
                + f"input_tokens={usage_payload.input_tokens} output_tokens={usage_payload.output_tokens} "
                + f"thinking_chars={len(thinking)} output_chars={len(output)}"
            )
            await self._broadcast(
                active,
                "on_done",
                output,
                usage_payload,
                turn_id=turn_id,
                thinking=thinking or None,
                final_status=final_status,
            )

        self._schedule_title_generation_if_needed(active, session_id, self._session_mgr.load_events(session_id))

    async def _finalize_failed_turn(
        self,
        active: ActiveSession,
        session_id: str,
        agent_prompts: list[str],
        *,
        turn_id: str,
        turn_event_start: int,
        latest_messages: list[ModelMessage] | None = None,
        terminal_message: str | None = None,
        save_progress: bool = False,
        pending_tool_message: str = _TURN_CANCELLED_TOOL_MESSAGE,
        error_traceback: str | None = None,
    ) -> None:
        self._close_turn_approvals(active, session_id)
        await self.requests_closed(active)
        active.llm_request_thinking.clear()
        if save_progress:
            self._save_turn_progress(session_id, active)
        await self._clear_llm_request_state(active)
        closed_tool_results = self._save_user_messages_on_failure(
            session_id,
            agent_prompts,
            turn_id=turn_id,
            turn_event_start=turn_event_start,
            latest_messages=latest_messages,
            terminal_message=terminal_message,
            pending_tool_message=pending_tool_message,
            error_traceback=error_traceback,
        )
        # Without this a live client keeps showing the calls the turn left open as running.
        for event in closed_tool_results:
            await self._broadcast(
                active,
                "on_tool_result",
                ToolResult(
                    tool=event["tool"],
                    output=event["result"],
                    exit_code=event["exit_code"],
                    tool_id=event.get("tool_id"),
                ),
            )
        # A failed run in the background sends nothing: the failure marker on its hints shows it instead.
        if (
            self._notification_router is not None
            and terminal_message
            and active.state.attributes.unattended
            and active.state.visibility == "foreground"
        ):
            terminal_event_index = len(self._session_mgr.load_events(session_id)) - 1
            delivered = await self._notification_router.dispatch_turn_outcome(
                session_id=session_id,
                assistant_event_index=terminal_event_index,
                # The error the automation ended with, past its prompt and tool calls.
                event_index=terminal_event_index,
                kind="unattended_turn_failed",
                title="Automation Failed",
                body=_truncate_for_log(terminal_message, 160),
            )
            if delivered.delivered_subscription_ids:
                notif_id = build_turn_outcome_notification_id(
                    session_id,
                    terminal_event_index,
                    "unattended_turn_failed",
                )
                active.pending_notifications[notif_id] = delivered.delivered_subscription_ids
        # Unlike ``done``, the error that follows carries no usage: refresh the gauges, which show
        # the reached budget right when the user goes to raise it.
        await self._broadcast_status(active, agent_running=False)

    def _close_turn_approvals(self, active: ActiveSession, session_id: str) -> None:
        """Deny the approvals this turn still waits on: nothing can act on a later answer.

        Runs before the turn's terminal event (final answer or error) is written, so the closing
        events stay inside the turn's event span (fork and reset cut at that event).
        """
        self._close_open_approval_requests(session_id)
        active.pending_approval_requests.clear()
        # Escalation callbacks block in proxy, git, and credential request tasks, not in the turn
        # task, so they outlive the turn. Each waiter is released so it denies; an answer that
        # arrives later finds nobody waiting (its request is now closed as denied).
        active.escalation_waiters.release_all()
        active.pending_escalations.clear()

    def _close_open_approval_requests(self, session_id: str) -> None:
        closing = closing_events_for_open_approvals(self._session_mgr.load_events(session_id))
        if closing:
            logger.info(f"Closing {len(closing)} unanswered approval request(s) in session {session_id}")
            self._session_mgr.append_events(session_id, closing)

    def _save_user_messages_on_failure(
        self,
        session_id: str,
        agent_prompts: list[str],
        *,
        turn_id: str,
        turn_event_start: int,
        latest_messages: list[ModelMessage] | None = None,
        terminal_message: str | None = None,
        pending_tool_message: str,
        error_traceback: str | None = None,
    ) -> list[dict[str, Any]]:
        """Persist the turn's user messages to history even when the agent turn fails.

        Without this the next turn would load stale history and the agent would
        have no memory of what the user said before the error. Returns the ``tool_result``
        events that closed the tool calls the turn left open.
        """
        if latest_messages is not None:
            history = list(latest_messages)
        else:
            history = self._session_mgr.load_history(session_id)
            history.append(ModelRequest(parts=[UserPromptPart(content=prompt) for prompt in agent_prompts]))
        history = self._complete_cancelled_model_history(history, pending_tool_message)
        if terminal_message:
            history.append(ModelResponse(parts=[TextPart(content=terminal_message)]))
        self._session_mgr.save_history(session_id, history)

        saved_events = self._session_mgr.load_events(session_id)
        events = self._complete_cancelled_events(saved_events, turn_event_start, pending_tool_message)
        closed_tool_results = events[len(saved_events) :]
        if terminal_message:
            error_event: dict[str, Any] = {
                "role": "error",
                "content": terminal_message,
                "turn_id": turn_id,
                "timestamp": datetime.now(tz=UTC).isoformat(),
            }
            if error_traceback:
                error_event["traceback"] = error_traceback
            events.append(error_event)
        self._session_mgr.save_events(session_id, events)
        return closed_tool_results

    def _complete_cancelled_model_history(
        self, messages: list[ModelMessage], pending_tool_message: str
    ) -> list[ModelMessage]:
        # carapace enables no native (provider-run) tools, so only function tool calls can be left open.
        pending: dict[str, ToolCallPart] = {}
        for message in messages:
            for part in message.parts:
                if isinstance(part, ToolCallPart):
                    pending.setdefault(part.tool_call_id, part)
                elif isinstance(part, ToolReturnPart):
                    pending.pop(part.tool_call_id, None)
        if not pending:
            return list(messages)
        synthetic_returns = [
            ToolReturnPart(
                tool_name=part.tool_name, content=pending_tool_message, tool_call_id=part.tool_call_id, outcome="failed"
            )
            for part in pending.values()
        ]
        return [*messages, ModelRequest(parts=synthetic_returns)]

    def _truncate_incomplete_model_history(self, messages: list[ModelMessage]) -> list[ModelMessage]:
        pending_tool_calls: set[str] = set()
        safe_prefix_end = 0
        for index, message in enumerate(messages):
            for part in message.parts:
                if isinstance(part, ToolCallPart):
                    pending_tool_calls.add(part.tool_call_id)
                # A retried ToolReturnPart resolves the call too: the model got a validation
                # retry instead of a result, but the call is answered and the turn continues.
                # Treating it as pending strands every later turn (history collapses).
                elif isinstance(part, ToolReturnPart):
                    pending_tool_calls.discard(part.tool_call_id)
            if not pending_tool_calls:
                safe_prefix_end = index + 1
        return messages[:safe_prefix_end]

    def _complete_cancelled_events(
        self, events: list[dict[str, Any]], turn_event_start: int, pending_tool_message: str
    ) -> list[dict[str, Any]]:
        """Append a ``tool_result`` saying *pending_tool_message* for every tool call the turn starting at
        *turn_event_start* left open.

        Earlier turns are out of scope: whatever they left without a result (a crash, imported
        sessions) is not this turn's to cancel.
        """
        completed = list(events)
        pending_tool_calls: list[dict[str, Any] | None] = []
        pending_index_by_id: dict[str, int] = {}
        pending_indexes_by_tool: dict[str, list[int]] = {}

        for event in completed[turn_event_start:]:
            role = event.get("role")
            tool = event.get("tool")
            tool_id = event.get("tool_id")

            if awaits_tool_result(event) and isinstance(tool, str):
                pending_index = len(pending_tool_calls)
                pending_tool_calls.append(event)
                if isinstance(tool_id, str) and tool_id:
                    pending_index_by_id[tool_id] = pending_index
                else:
                    pending_indexes_by_tool.setdefault(tool, []).append(pending_index)
                continue

            if role != "tool_result":
                continue

            resolved_index: int | None = None
            if isinstance(tool_id, str) and tool_id:
                resolved_index = pending_index_by_id.pop(tool_id, None)
            elif isinstance(tool, str):
                queue = pending_indexes_by_tool.get(tool)
                if queue:
                    resolved_index = queue.pop(0)
                    if not queue:
                        pending_indexes_by_tool.pop(tool, None)

            if resolved_index is not None:
                pending_tool_calls[resolved_index] = None

        for pending_call in pending_tool_calls:
            if pending_call is None:
                continue
            synthetic_result: dict[str, Any] = {
                "role": "tool_result",
                "tool": pending_call.get("tool"),
                "result": pending_tool_message,
                "exit_code": 130,
                "timestamp": datetime.now(tz=UTC).isoformat(),
            }
            tool_id = pending_call.get("tool_id")
            if isinstance(tool_id, str) and tool_id:
                synthetic_result["tool_id"] = tool_id
            if model_tool_call_id := pending_call.get("model_tool_call_id"):
                synthetic_result["model_tool_call_id"] = model_tool_call_id
            completed.append(synthetic_result)

        return completed

    def _truncate_incomplete_events(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        tools_with_results = {
            event.get("tool")
            for event in events
            if event.get("role") == "tool_result" and isinstance(event.get("tool"), str)
        }
        pending_by_tool: dict[str, int] = {}
        safe_prefix_end = 0

        for index, event in enumerate(events):
            role = event.get("role")
            tool = event.get("tool")
            if not isinstance(tool, str):
                tool = ""

            if awaits_tool_result(event) and tool in tools_with_results:
                pending_by_tool[tool] = pending_by_tool.get(tool, 0) + 1
            elif role == "tool_result" and tool in tools_with_results:
                outstanding = pending_by_tool.get(tool, 0)
                if outstanding > 0:
                    if outstanding == 1:
                        pending_by_tool.pop(tool, None)
                    else:
                        pending_by_tool[tool] = outstanding - 1

            if not pending_by_tool:
                safe_prefix_end = index + 1

        # Tool-name pairing above mistakes calls that never emit a paired result (e.g. imported
        # sessions with id-less results) for an interrupted turn and truncates past them. Never cut
        # before the last completed turn: its terminal event proves every event up to it is intact
        # and forkable.
        turns = completed_event_turns(events)
        if turns:
            safe_prefix_end = max(safe_prefix_end, turns[-1].end_event_index + 1)

        return events[:safe_prefix_end]

"""Send now: a queued message the running turn hands to the agent at its next model call."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryFeedbackPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from carapace.models.session import TurnTrigger
from carapace.security.context import UserMessageEntry
from carapace.session.errors import SessionConflictError
from carapace.session.manager import SessionManager
from carapace.session.transcript import completed_event_turns, completed_model_turn_end_indexes
from carapace.ws_models import ApprovalResponse, MessageQueued, TurnMessage
from tests.session_helpers import _FakeSubscriber
from tests.test_autonomy_limit import _engine_with_model, _finish_turn, _read_calls, _tool_returns, _wait_until
from tests.test_multi_message_turns import _TRIGGER


def _user_prompts(message: ModelMessage) -> list[str]:
    return [p.content for p in message.parts if isinstance(p, UserPromptPart) and isinstance(p.content, str)]


def _user_events(events: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(e["content"], e["turn_id"]) for e in events if e["role"] == "user"]


def test_a_marked_message_joins_the_next_request_after_the_tool_results(tmp_path: Path, db_factory) -> None:
    requests: list[list[ModelMessage]] = []
    streaks: list[int] = []

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        requests.append(messages)
        streaks.append(active.autonomy.count)
        return _read_calls("c1") if not _tool_returns(messages) else ModelResponse(parts=[TextPart(content="done")])

    async def _run() -> None:
        nonlocal active
        engine, active, sub = _engine_with_model(tmp_path, db_factory, respond, limit=10)
        sid = active.state.session_id
        queued: dict[str, str] = {}

        async def _read_while_the_user_writes(*_args: Any, **_kwargs: Any) -> str:
            for content in ("older", "urgent"):
                answer = await engine.send_message(sid, TurnMessage(content=content))
                assert isinstance(answer, MessageQueued)
                queued[content] = answer.queued_message_id
            await engine.send_queued_message_now(sid, queued["urgent"])
            return "content"

        engine.sandbox_mgr.file_read = _read_while_the_user_writes
        await engine.send_message(sid, TurnMessage(content="go"))
        await _wait_until(lambda: len(requests) == 3)
        await _finish_turn(active)

        # The marked message overtook the older one and rode in with the tool's result.
        second = requests[1][-1]
        assert isinstance(second, ModelRequest)
        assert [type(p) for p in second.parts] == [ToolReturnPart, UserPromptPart]
        assert _user_prompts(second) == ["urgent"]
        # Handing it over restarted the autonomous streak the tool call had begun.
        assert streaks[1] == 0
        # The older message started the next turn once this one answered.
        assert _user_prompts(requests[2][-1]) == ["older"]

        events = engine.session_mgr.load_events(sid)
        [(_, first_turn), (_, handed_over_turn), (_, next_turn)] = _user_events(events)
        assert (first_turn, handed_over_turn) == (events[0]["turn_id"], first_turn) and next_turn != first_turn
        roles = [e["role"] for e in events]
        assert roles[: roles.index("assistant") + 1] == ["user", "tool_call", "tool_result", "user", "assistant"]
        assert sub.user_messages == ["go", "urgent", "older"]
        assert UserMessageEntry(content="urgent") in active.security.action_log
        history = engine.session_mgr.load_history(sid)
        assert any(_user_prompts(m) == ["urgent"] and isinstance(m, ModelRequest) for m in history)
        with pytest.raises(SessionConflictError, match="no longer queued"):
            engine.recall_queued_message(sid, queued["urgent"])

    active: Any = None
    asyncio.run(_run())


def test_a_marked_message_the_turn_never_reads_starts_the_next_turn(tmp_path: Path, db_factory) -> None:
    requests: list[list[ModelMessage]] = []

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        requests.append(messages)
        if len(requests) == 1:
            # Marked while the model writes its final answer: there is no next model call in this turn.
            queued = engine.session_mgr.enqueue(active.state.session_id, TurnMessage(content="late"))
            engine.session_mgr.mark_send_now(active.state.session_id, queued.id)
        return ModelResponse(parts=[TextPart(content="ok")])

    async def _run() -> None:
        nonlocal engine, active
        engine, active, _sub = _engine_with_model(tmp_path, db_factory, respond, limit=10)
        await engine.send_message(active.state.session_id, TurnMessage(content="go"))
        await _wait_until(lambda: len(requests) == 2)
        await _finish_turn(active)

        assert [_user_prompts(r[-1]) for r in requests] == [["go"], ["late"]]
        assert engine.session_mgr.load_queue(active.state.session_id) == []

    engine: Any = None
    active: Any = None
    asyncio.run(_run())


def test_a_marked_message_reaches_the_run_after_an_approval(tmp_path: Path, db_factory) -> None:
    requests: list[list[ModelMessage]] = []

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        requests.append(messages)
        done = len(_tool_returns(messages))
        return _read_calls(f"c{done + 1}") if done < 2 else ModelResponse(parts=[TextPart(content="done")])

    async def _run() -> None:
        engine, active, _sub = _engine_with_model(tmp_path, db_factory, respond, limit=1)
        sid = active.state.session_id
        await engine.send_message(sid, TurnMessage(content="go"))
        await _wait_until(lambda: bool(active.pending_approval_requests))

        answer = await engine.send_message(sid, TurnMessage(content="while you wait"))
        assert isinstance(answer, MessageQueued)
        await engine.send_queued_message_now(sid, answer.queued_message_id)
        await engine.submit_approval(sid, ApprovalResponse(tool_call_id="c2", approved=True))
        await _finish_turn(active)

        resumed = requests[-1][-1]
        assert [type(p) for p in resumed.parts] == [ToolReturnPart, UserPromptPart]
        assert _user_prompts(resumed) == ["while you wait"]
        assert any(_user_prompts(m) == ["while you wait"] for m in engine.session_mgr.load_history(sid))

    asyncio.run(_run())


def test_send_now_in_an_idle_session_starts_a_turn_with_the_whole_queue(tmp_path: Path, db_factory) -> None:
    requests: list[list[ModelMessage]] = []

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        requests.append(messages)
        return ModelResponse(parts=[TextPart(content="ok")])

    async def _run() -> None:
        engine, active, _sub = _engine_with_model(tmp_path, db_factory, respond, limit=10)
        sid = active.state.session_id
        # A failed turn left these behind.
        engine.session_mgr.enqueue(sid, TurnMessage(content="first"))
        second = engine.session_mgr.enqueue(sid, TurnMessage(content="second"))

        await engine.send_queued_message_now(sid, second.id)
        await _finish_turn(active)

        assert [_user_prompts(r[-1]) for r in requests] == [["first", "second"]]
        with pytest.raises(SessionConflictError, match="no longer queued"):
            await engine.send_queued_message_now(sid, second.id)

    asyncio.run(_run())


def test_a_queued_run_waits_unmarked_and_the_user_can_send_it_now(tmp_path: Path, db_factory) -> None:
    requests: list[list[ModelMessage]] = []

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        requests.append(messages)
        return _read_calls("c1") if not _tool_returns(messages) else ModelResponse(parts=[TextPart(content="done")])

    async def _run() -> None:
        engine, active, _sub = _engine_with_model(tmp_path, db_factory, respond, limit=10)
        sid = active.state.session_id
        run = TurnMessage(content="New mail from the plumber.", trigger=_TRIGGER)

        async def _read_while_a_run_arrives(*_args: Any, **_kwargs: Any) -> str:
            queued = await engine.submit_run(sid, run)
            assert isinstance(queued, MessageQueued)
            # Automations never mark their own runs.
            assert [m.send_now for m in engine.session_mgr.load_queue(sid)] == [False]
            await engine.send_queued_message_now(sid, queued.queued_message_id)
            return "content"

        engine.sandbox_mgr.file_read = _read_while_a_run_arrives
        await engine.send_message(sid, TurnMessage(content="go"))
        await _wait_until(lambda: len(requests) == 2)
        await _finish_turn(active)

        assert _user_prompts(requests[1][-1]) == ["New mail from the plumber."]
        handed_over = [e for e in engine.session_mgr.load_events(sid) if e["role"] == "user"][-1]
        assert TurnTrigger.model_validate(handed_over["trigger"]) == _TRIGGER

    asyncio.run(_run())


def test_a_message_handed_over_after_retry_feedback_starts_no_turn(tmp_path: Path, db_factory) -> None:
    """An unattended agent that answers in plain text gets feedback, not a tool return; a hand-over rides with it."""
    requests: list[list[ModelMessage]] = []

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        requests.append(messages)
        if len(requests) == 1:
            queued = engine.session_mgr.enqueue(active.state.session_id, TurnMessage(content="also the spam folder"))
            engine.session_mgr.mark_send_now(active.state.session_id, queued.id)
            return ModelResponse(parts=[TextPart(content="Sorting the mail now.")])
        return ModelResponse(parts=[ToolCallPart(tool_name="task_done", args={"result": "sorted"}, tool_call_id="d")])

    async def _run() -> None:
        nonlocal engine, active
        engine, active, _sub = _engine_with_model(tmp_path, db_factory, respond, limit=10, unattended=True)
        sid = active.state.session_id
        await engine.send_message(sid, TurnMessage(content="sort my mail"))
        await _wait_until(lambda: len(requests) == 2)
        await _finish_turn(active)

        history = engine.session_mgr.load_history(sid)
        events = engine.session_mgr.load_events(sid)
        [handed_over] = [
            m for m in history if isinstance(m, ModelRequest) and "also the spam folder" in _user_prompts(m)
        ]
        assert [type(p) for p in handed_over.parts] == [RetryFeedbackPart, UserPromptPart]
        assert len(completed_model_turn_end_indexes(history)) == len(completed_event_turns(events)) == 1
        # The transcript shows the message after the narration it followed, as the history has it.
        assert [e["content"] for e in events] == [
            "sort my mail",
            "Sorting the mail now.",
            "also the spam folder",
            "sorted",
        ]

    engine: Any = None
    active: Any = None
    asyncio.run(_run())


class _StopOnHandOver(_FakeSubscriber):
    def __init__(self, engine: Any, sid: str) -> None:
        super().__init__()
        self._engine, self._sid = engine, sid

    async def on_user_message(self, content: str, **kwargs: Any) -> None:
        await super().on_user_message(content, **kwargs)
        if content == "urgent":
            await self._engine.submit_cancel(self._sid)


def test_a_stop_right_at_the_hand_over_keeps_the_message_in_history_and_log(tmp_path: Path, db_factory) -> None:
    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        if not info.function_tools:
            yield "title"
            return
        if not _tool_returns(messages):
            yield {0: DeltaToolCall(name="read", json_args='{"path": "a.txt"}', tool_call_id="c1")}
            return
        await asyncio.Event().wait()  # the request with the handed-over message runs until the Stop
        yield "never"

    async def _run() -> None:
        engine, active, _sub = _engine_with_model(tmp_path, db_factory, lambda *_: ModelResponse(parts=[]), limit=10)
        engine._model_factory = lambda _name, *, user: FunctionModel(stream_function=stream)
        sid = active.state.session_id
        engine.subscribe(sid, _StopOnHandOver(engine, sid))

        async def _read_and_mark(*_args: Any, **_kwargs: Any) -> str:
            answer = await engine.send_message(sid, TurnMessage(content="urgent"))
            assert isinstance(answer, MessageQueued)
            await engine.send_queued_message_now(sid, answer.queued_message_id)
            return "content"

        engine.sandbox_mgr.file_read = _read_and_mark
        await engine.send_message(sid, TurnMessage(content="go"))
        await _wait_until(lambda: any(e["role"] == "error" for e in engine.session_mgr.load_events(sid)))
        await _finish_turn(active)

        history = engine.session_mgr.load_history(sid)
        assert any("urgent" in _user_prompts(m) for m in history if isinstance(m, ModelRequest))
        assert UserMessageEntry(content="urgent") in active.security.action_log
        assert engine.session_mgr.load_queue(sid) == []

    asyncio.run(_run())


def test_marks_end_with_a_turn_that_does_not_hand_the_queue_on(tmp_path: Path, db_factory) -> None:
    def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        queued = engine.session_mgr.enqueue(active.state.session_id, TurnMessage(content="marked"))
        engine.session_mgr.mark_send_now(active.state.session_id, queued.id)
        raise RuntimeError("provider down")

    async def _run() -> None:
        nonlocal engine, active
        engine, active, sub = _engine_with_model(tmp_path, db_factory, respond, limit=10)
        sid = active.state.session_id
        await engine.send_message(sid, TurnMessage(content="go"))
        await _finish_turn(active)

        assert [(m.content, m.send_now) for m in engine.session_mgr.load_queue(sid)] == [("marked", False)]
        await _wait_until(lambda: sub.queue_updates[-1:] == [["marked"]])

    engine: Any = None
    active: Any = None
    asyncio.run(_run())


def test_a_start_unmarks_every_queued_message(tmp_path: Path, db_factory) -> None:
    sessions = SessionManager(db_factory, tmp_path)
    sid = sessions.create_session("user", user="thies").session_id
    sessions.mark_send_now(sid, sessions.enqueue(sid, TurnMessage(content="marked")).id)

    sessions.clear_all_send_now()

    assert [m.send_now for m in sessions.load_queue(sid)] == [False]

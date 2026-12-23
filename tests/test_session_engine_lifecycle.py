"""SessionEngine lifecycle, cancellation, retry, and reset tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import ANY, patch

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.usage import RunUsage

import carapace.usage as usage_mod
from carapace.sandbox.runtime import SandboxDiedError
from carapace.security.context import ApprovalEntry
from carapace.session.errors import SessionConflictError, UnknownTargetError
from carapace.session.open_approvals import ORPHANED_APPROVAL_MESSAGE
from carapace.usage import LlmContext, LlmRequestState
from carapace.ws_models import ApprovalRequest, EscalationResponse, TurnMessage
from tests.model_entries import model_entry
from tests.session_helpers import (
    _FakeSubscriber,
    _make_engine,
    _patch_sentinel,
    _until,
    _without_timestamps,
)


def test_subscribe_duplicate_prevention(tmp_path: Path, db_factory):
    """Subscribing the same subscriber twice does not duplicate it."""
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id

        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)
        engine.subscribe(sid, sub)

        active = engine.get_active(sid)
        assert active is not None
        assert active.subscribers.count(sub) == 1


def test_get_active_returns_none_before_activation(tmp_path: Path, db_factory):
    """get_active returns None for a session that hasn't been activated."""
    engine = _make_engine(tmp_path, session_factory=db_factory)
    state = engine.session_mgr.create_session("user", user="thies")
    assert engine.get_active(state.session_id) is None


def test_get_or_activate_loads_session(tmp_path: Path, db_factory):
    """get_or_activate loads the session from disk and makes it active."""
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id

        assert engine.get_active(sid) is None
        active = engine.get_or_activate(sid)
        assert active is not None
        assert active.state.session_id == sid
        assert engine.get_active(sid) is active


def test_get_or_activate_unknown_session_raises(tmp_path: Path, db_factory):
    """get_or_activate raises KeyError for a nonexistent session."""
    engine = _make_engine(tmp_path, session_factory=db_factory)
    with pytest.raises(KeyError):
        engine.get_or_activate("nonexistent")


def test_deactivate_removes_session(tmp_path: Path, db_factory):
    """deactivate removes the session from active memory."""
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id

        engine.get_or_activate(sid)
        assert engine.get_active(sid) is not None

        engine.deactivate(sid)
        assert engine.get_active(sid) is None


def test_deactivate_denies_an_open_push_request(tmp_path: Path, db_factory):
    """Nobody can answer it any more, and without a turn (the UI's push button) nothing else would end the wait."""
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        push = {
            "kind": "git_push",
            "command": "git push",
            "explanation": "big",
            "ref": "refs/heads/main",
            "changed_files": [],
            "changed_files_left_out": [],
        }

        async def _run() -> object:
            waiter = asyncio.create_task(engine._make_escalation_cb(active)(sid, "git push", push))
            await _until(lambda: bool(active.pending_escalations))
            engine.deactivate(sid)
            return await asyncio.wait_for(waiter, 5)

        assert asyncio.run(_run()) is None
        answers = [event for event in engine.session_mgr.load_events(sid) if event.get("decision") is not None]
        assert [(event["role"], event["decision"], event["message"]) for event in answers] == [
            ("git_push_approval", "deny", "Session was closed before a decision was made.")
        ]


def test_deactivate_idempotent(tmp_path: Path, db_factory):
    """Deactivating an already-deactivated session does not raise."""
    engine = _make_engine(tmp_path, session_factory=db_factory)
    engine.deactivate("nonexistent")


def test_unsubscribe_removes_subscriber(tmp_path: Path, db_factory):
    """unsubscribe removes the subscriber from the list."""
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id

        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)
        active = engine.get_active(sid)
        assert active is not None
        assert sub in active.subscribers

        engine.unsubscribe(sid, sub)
        assert sub not in active.subscribers


def test_unsubscribe_nonexistent_is_safe(tmp_path: Path, db_factory):
    """Unsubscribing a subscriber that was never added does not raise."""
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id

        engine.get_or_activate(sid)
        engine.unsubscribe(sid, _FakeSubscriber())


def test_recorded_usage_is_saved_at_once(tmp_path: Path, db_factory):
    """Every change of an active session's usage reaches the database right away, not with the turn's end."""
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)

        active.usage_tracker.record(model_entry("test-model"), "sentinel", RunUsage(requests=1, input_tokens=42))
        active.usage_tracker.record_tool_call()

        reloaded = engine.session_mgr.load_usage(sid)
        assert (reloaded.total_input, reloaded.tool_calls) == (42, 1)


def test_submit_cancel_stops_task(tmp_path: Path, db_factory):
    """submit_cancel cancels the running agent task."""

    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id

        engine.subscribe(sid, _FakeSubscriber())
        active = engine.get_active(sid)
        assert active is not None

        active.agent_task = asyncio.create_task(asyncio.sleep(999))

        await engine.submit_cancel(sid)
        assert active.agent_task is None

    with _patch_sentinel():
        asyncio.run(_run())


def test_submit_cancel_persists_interruption_marker(tmp_path: Path, db_factory):
    """Cancelled turns are persisted with a terminal assistant message."""

    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id

        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)

        started = asyncio.Event()

        async def _hanging_turn(*_args: Any, **_kwargs: Any) -> tuple[list[Any], str, str]:
            started.set()
            await asyncio.sleep(999)
            return [], "unreachable", ""

        with patch("carapace.session.engine.run_agent_turn", new=_hanging_turn):
            await engine.send_message(sid, TurnMessage(content="hello"))
            await started.wait()
            await engine.submit_cancel(sid)

        history = engine.session_mgr.load_history(sid)
        assert len(history) == 2
        assert isinstance(history[0], ModelRequest)
        assert any(isinstance(part, UserPromptPart) and part.content == "hello" for part in history[0].parts)
        assert isinstance(history[1], ModelResponse)
        assert any(
            isinstance(part, TextPart) and part.content == "The previous turn was interrupted before completion."
            for part in history[1].parts
        )

        events = engine.session_mgr.load_events(sid)
        assert all("timestamp" in event for event in events[-2:])
        assert _without_timestamps(events[-2:]) == [
            {"role": "user", "content": "hello", "turn_id": ANY},
            {"role": "error", "content": "The previous turn was interrupted before completion.", "turn_id": ANY},
        ]
        assert sub.cancelled == 1

    with _patch_sentinel():
        asyncio.run(_run())


def test_submit_cancel_persists_interrupted_llm_request_log(tmp_path: Path, db_factory):
    """Cancelled in-flight LLM requests are saved in the request log as interrupted."""

    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id

        engine.subscribe(sid, _FakeSubscriber())

        started_at = datetime(2026, 5, 2, 12, 0, tzinfo=UTC)

        request_state = LlmRequestState(
            request_id="req-1",
            source="agent",
            model_name="anthropic:claude-haiku-4-5",
            started_at=started_at,
            phase="thinking",
            first_thinking_at=started_at,
            last_thinking_at=started_at + timedelta(seconds=1),
        )

        started = asyncio.Event()

        async def _hanging_turn(*_args: Any, **_kwargs: Any) -> tuple[list[Any], str, str]:
            sink = usage_mod._llm_request_sink.get()
            assert sink is not None
            await sink.on_request_started(request_state)
            started.set()
            try:
                await asyncio.sleep(999)
            except asyncio.CancelledError:
                # What LlmRequestLogCapability reports when a stop cancels its request.
                await sink.on_context(
                    LlmContext(
                        request_id="req-1",
                        role="agent",
                        model_name="anthropic:claude-haiku-4-5",
                        status="interrupted",
                        started_at=started_at,
                        instructions=[],
                        messages=[],
                        tool_definitions=[],
                    )
                )
                raise
            return [], "unreachable", ""

        with patch("carapace.session.engine.run_agent_turn", new=_hanging_turn):
            await engine.send_message(sid, TurnMessage(content="hello"))
            await started.wait()
            await engine.submit_cancel(sid)

        log = engine.session_mgr.load_llm_request_log(sid)
        assert len(log.records) == 1
        record = log.records[0]
        assert record.request_id == "req-1"
        assert record.source == "agent"
        assert record.model_name == "anthropic:claude-haiku-4-5"
        assert record.outcome == "interrupted"
        assert record.input_tokens == 0
        assert record.output_tokens == 0
        assert record.started_at == started_at
        assert record.first_thinking_at == started_at
        assert record.last_thinking_at == started_at + timedelta(seconds=1)
        assert record.completed_at is None
        assert engine.session_mgr.load_llm_request_state(sid) is None

    with _patch_sentinel():
        asyncio.run(_run())


def test_submit_cancel_refuses_when_no_turn_runs(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        with pytest.raises(SessionConflictError, match="No turn is running"):
            await engine.submit_cancel("nonexistent")

    asyncio.run(_run())


def test_submit_cancel_closes_pending_tool_approval(tmp_path: Path, db_factory):
    """A tool approval the cancelled turn waited on is denied by the system inside the turn."""

    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        engine.subscribe(sid, _FakeSubscriber())
        active = engine.get_active(sid)
        assert active is not None

        async def _turn_awaiting_approval(*_args: Any, **kwargs: Any) -> tuple[list[Any], str, str]:
            await kwargs["send_approval_request"](ApprovalRequest(tool_call_id="call-1", tool="exec", args={}))
            await kwargs["collect_approvals"]({"call-1"})
            return [], "unreachable", ""

        with patch("carapace.session.engine.run_agent_turn", new=_turn_awaiting_approval):
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _until(lambda: active.pending_approval_requests)
            await engine.submit_cancel(sid)

        events = _without_timestamps(engine.session_mgr.load_events(sid))
        assert [event["role"] for event in events] == ["user", "approval_request", "approval_response", "error"]
        assert events[2] == {
            "role": "approval_response",
            "tool_call_id": "call-1",
            "decision": "denied",
            "decision_source": "system",
            "message": ORPHANED_APPROVAL_MESSAGE,
        }
        assert active.pending_approval_requests == []

    with _patch_sentinel():
        asyncio.run(_run())


def test_failed_turn_closes_pending_escalation_and_releases_its_waiter(tmp_path: Path, db_factory):
    """An escalation still open when the turn fails is denied and its callback stops waiting."""

    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        engine.subscribe(sid, _FakeSubscriber())
        active = engine.get_active(sid)
        assert active is not None
        escalate = engine._make_escalation_cb(active)
        waiters: list[asyncio.Task[Any]] = []

        async def _turn_failing_during_escalation(*_args: Any, **_kwargs: Any) -> tuple[list[Any], str, str]:
            # Escalations block in proxy/git/credential request tasks, not in the turn task.
            waiters.append(
                asyncio.create_task(escalate(sid, "evil.example", {"kind": "domain_access", "command": "curl"}))
            )
            await asyncio.sleep(0)
            raise RuntimeError("model exploded")

        with patch("carapace.session.engine.run_agent_turn", new=_turn_failing_during_escalation):
            await engine.send_message(sid, TurnMessage(content="hello"))
            assert active.agent_task is not None
            await active.agent_task

        # Released without the user's answer.
        assert await asyncio.wait_for(waiters[0], timeout=1) is None
        assert active.pending_escalations == []

        events = _without_timestamps(engine.session_mgr.load_events(sid))
        assert [event["role"] for event in events] == [
            "user",
            "domain_access_approval",
            "domain_access_approval",
            "error",
        ]
        assert events[2] == {
            "role": "domain_access_approval",
            "request_id": events[1]["request_id"],
            "domain": "evil.example",
            "command": "curl",
            "decision": "deny",
            "decision_source": "system",
            "message": ORPHANED_APPROVAL_MESSAGE,
        }

    with _patch_sentinel():
        asyncio.run(_run())


def test_cancel_closes_escalation_whose_waiter_saw_the_cancel_first(tmp_path: Path, db_factory):
    """The escalation waiter can consume submit_cancel's signal before the turn finalizes.

    It then drops its pending entry without writing a response, so only the event log still
    shows the request as open.
    """

    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        engine.subscribe(sid, _FakeSubscriber())
        active = engine.get_active(sid)
        assert active is not None
        escalate = engine._make_escalation_cb(active)
        waiters: list[asyncio.Task[Any]] = []

        async def _turn_with_suspending_cleanup(*_args: Any, **_kwargs: Any) -> tuple[list[Any], str, str]:
            waiters.append(
                asyncio.create_task(escalate(sid, "evil.example", {"kind": "domain_access", "command": "curl"}))
            )
            try:
                await asyncio.sleep(999)
            finally:
                # Tool and stream cleanup suspends while the cancellation unwinds.
                await asyncio.sleep(0.01)
            return [], "unreachable", ""

        with patch("carapace.session.engine.run_agent_turn", new=_turn_with_suspending_cleanup):
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _until(lambda: active.pending_escalations)
            await engine.submit_cancel(sid)

        assert await asyncio.wait_for(waiters[0], timeout=1) is None
        assert active.pending_escalations == []
        events = _without_timestamps(engine.session_mgr.load_events(sid))
        assert [event["role"] for event in events] == [
            "user",
            "domain_access_approval",
            "domain_access_approval",
            "error",
        ]
        assert events[2]["decision"] == "deny"
        assert events[2]["decision_source"] == "system"

    with _patch_sentinel():
        asyncio.run(_run())


def test_concurrent_escalations_answered_in_reverse_order_reach_their_own_waiters(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        escalate = engine._make_escalation_cb(active)

        first = asyncio.create_task(escalate(sid, "a.example", {"kind": "domain_access", "command": "curl a"}))
        second = asyncio.create_task(escalate(sid, "b.example", {"kind": "domain_access", "command": "curl b"}))
        await _until(lambda: len(active.pending_escalations) == 2)
        first_id, second_id = (pending["request_id"] for pending in active.pending_escalations)

        await engine.submit_approval(sid, EscalationResponse(request_id=second_id, decision="deny"))
        await engine.submit_approval(sid, EscalationResponse(request_id=first_id, decision="allow"))

        assert (await asyncio.wait_for(first, timeout=1)).allowed is True
        assert (await asyncio.wait_for(second, timeout=1)).allowed is False
        assert active.pending_escalations == []

    with _patch_sentinel():
        asyncio.run(_run())


def test_cancel_releases_every_waiting_escalation(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        engine.subscribe(sid, _FakeSubscriber())
        active = engine.get_active(sid)
        assert active is not None
        escalate = engine._make_escalation_cb(active)
        waiters: list[asyncio.Task[Any]] = []

        async def _turn_with_two_escalations(*_args: Any, **_kwargs: Any) -> tuple[list[Any], str, str]:
            for domain in ("a.example", "b.example"):
                waiters.append(asyncio.create_task(escalate(sid, domain, {"kind": "domain_access", "command": "curl"})))
            await asyncio.sleep(999)
            return [], "unreachable", ""

        with patch("carapace.session.engine.run_agent_turn", new=_turn_with_two_escalations):
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _until(lambda: len(active.pending_escalations) == 2)
            await engine.submit_cancel(sid)

        decisions = await asyncio.wait_for(asyncio.gather(*waiters), timeout=1)
        assert decisions == [None, None]
        assert active.pending_escalations == []

    with _patch_sentinel():
        asyncio.run(_run())


def test_answer_that_races_turn_closure_does_not_allow(tmp_path: Path, db_factory):
    """The answer resolves the waiter's future, but the turn closes the request (as denied)
    before the waiter resumes: the closure wins, and no user decision follows it."""

    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        escalate = engine._make_escalation_cb(active)

        waiter = asyncio.create_task(escalate(sid, "a.example", {"kind": "domain_access", "command": "curl"}))
        await _until(lambda: active.pending_escalations)
        [pending] = active.pending_escalations
        active.autonomy.count = 3
        await engine.submit_approval(sid, EscalationResponse(request_id=pending["request_id"], decision="allow"))
        engine._close_turn_approvals(active, sid)

        assert await asyncio.wait_for(waiter, timeout=1) is None
        assert active.autonomy.count == 3
        events = _without_timestamps(engine.session_mgr.load_events(sid))
        assert [(event["role"], event.get("decision_source")) for event in events] == [
            ("domain_access_approval", None),
            ("domain_access_approval", "system"),
        ]

    with _patch_sentinel():
        asyncio.run(_run())


def test_new_escalation_supersedes_a_stale_one_for_the_same_domain(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        security = active.security
        assert security is not None
        context = {"kind": "domain_access", "command": "curl"}

        active.autonomy.count = 3
        stale = asyncio.create_task(security.escalate_to_user("a.example", context, exec_generation=0))
        await _until(lambda: active.pending_escalations)
        fresh = asyncio.create_task(security.escalate_to_user("a.example", context, exec_generation=0))

        assert (await asyncio.wait_for(stale, timeout=1)).allowed is False
        # Superseding is not a human interaction: no autonomy reset, and no user decision for the sentinel.
        assert active.autonomy.count == 3
        assert not any(isinstance(entry, ApprovalEntry) for entry in security.action_log)
        [pending] = active.pending_escalations
        await engine.submit_approval(sid, EscalationResponse(request_id=pending["request_id"], decision="allow"))
        assert (await asyncio.wait_for(fresh, timeout=1)).allowed is True
        assert active.autonomy.count == 0
        assert [entry for entry in security.action_log if isinstance(entry, ApprovalEntry)] == [
            ApprovalEntry(tool="domain_access", args={"domain": "a.example"}, decision="approved")
        ]

    with _patch_sentinel():
        asyncio.run(_run())


def test_turn_without_approvals_leaves_events_alone(tmp_path: Path, db_factory):
    """A turn that raised no approval request appends no closing events."""

    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        engine.subscribe(sid, _FakeSubscriber())
        active = engine.get_active(sid)
        assert active is not None

        async def _plain_turn(*_args: Any, **_kwargs: Any) -> tuple[list[Any], str, str, None]:
            return [], "done", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_plain_turn):
            await engine.send_message(sid, TurnMessage(content="hello"))
            assert active.agent_task is not None
            await active.agent_task

        events = _without_timestamps(engine.session_mgr.load_events(sid))
        assert [event["role"] for event in events] == ["user", "assistant"]

    with _patch_sentinel():
        asyncio.run(_run())


def test_retry_latest_turn_rewinds_and_restarts(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id

        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)

        engine.session_mgr.save_events(
            sid,
            [
                {"role": "user", "content": "first"},
                {"role": "assistant", "content": "first answer"},
                {"role": "user", "content": "second"},
                {"role": "assistant", "content": "second answer"},
            ],
        )
        engine.session_mgr.save_history(
            sid,
            [
                ModelRequest(parts=[UserPromptPart(content="first")]),
                ModelResponse(parts=[TextPart(content="first answer")]),
                ModelRequest(parts=[UserPromptPart(content="second")]),
                ModelResponse(parts=[TextPart(content="second answer")]),
            ],
        )

        async def _fake_run_turn(
            prompts: list[str],
            _deps: Any,
            message_history: list[Any],
            **_kwargs: Any,
        ) -> tuple[list[Any], str, str, None]:
            assert prompts == ["second"]
            assert len(message_history) == 2
            assert isinstance(message_history[0], ModelRequest)
            assert isinstance(message_history[1], ModelResponse)
            return (
                [
                    *message_history,
                    ModelRequest(parts=[UserPromptPart(content="second")]),
                    ModelResponse(parts=[TextPart(content="retried answer")]),
                ],
                "retried answer",
                "",
                None,
            )

        with patch("carapace.session.engine.run_agent_turn", new=_fake_run_turn):
            await engine.retry_latest_turn(sid)
            active = engine.get_active(sid)
            assert active is not None and active.agent_task is not None
            await active.agent_task

        events = engine.session_mgr.load_events(sid)
        assert _without_timestamps(events) == [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "first answer"},
            {"role": "user", "content": "second", "turn_id": ANY},
            {"role": "assistant", "content": "retried answer", "turn_id": ANY},
        ]

        history = engine.session_mgr.load_history(sid)
        assert len(history) == 4
        assert isinstance(history[-1], ModelResponse)
        assert any(isinstance(part, TextPart) and part.content == "retried answer" for part in history[-1].parts)

    with _patch_sentinel():
        asyncio.run(_run())


def test_retry_latest_turn_after_failure_uses_terminal_marker_history(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id

        engine.session_mgr.save_events(
            sid,
            [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "The previous turn failed before completion."},
            ],
        )
        engine.session_mgr.save_history(
            sid,
            [
                ModelRequest(parts=[UserPromptPart(content="hello")]),
                ModelResponse(parts=[TextPart(content="The previous turn failed before completion.")]),
            ],
        )

        async def _fake_run_turn(
            prompts: list[str],
            _deps: Any,
            message_history: list[Any],
            **_kwargs: Any,
        ) -> tuple[list[Any], str, str, None]:
            assert prompts == ["hello"]
            assert message_history == []
            return (
                [
                    ModelRequest(parts=[UserPromptPart(content="hello")]),
                    ModelResponse(parts=[TextPart(content="recovered")]),
                ],
                "recovered",
                "",
                None,
            )

        with patch("carapace.session.engine.run_agent_turn", new=_fake_run_turn):
            await engine.retry_latest_turn(sid)
            active = engine.get_active(sid)
            assert active is not None and active.agent_task is not None
            await active.agent_task

        events = engine.session_mgr.load_events(sid)
        assert _without_timestamps(events) == [
            {"role": "user", "content": "hello", "turn_id": ANY},
            {"role": "assistant", "content": "recovered", "turn_id": ANY},
        ]

    with _patch_sentinel():
        asyncio.run(_run())


def test_reset_to_turn_rewinds_later_turns(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id

        engine.session_mgr.save_events(
            sid,
            [
                {"role": "user", "content": "first"},
                {"role": "assistant", "content": "first answer"},
                {"role": "user", "content": "second"},
                {"role": "assistant", "content": "second answer"},
            ],
        )
        engine.session_mgr.save_history(
            sid,
            [
                ModelRequest(parts=[UserPromptPart(content="first")]),
                ModelResponse(parts=[TextPart(content="first answer")]),
                ModelRequest(parts=[UserPromptPart(content="second")]),
                ModelResponse(parts=[TextPart(content="second answer")]),
            ],
        )

        await engine.reset_to_turn(sid, 1)

        events = engine.session_mgr.load_events(sid)
        assert _without_timestamps(events) == [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "first answer"},
        ]

        history = engine.session_mgr.load_history(sid)
        assert len(history) == 2
        assert isinstance(history[0], ModelRequest)
        assert isinstance(history[1], ModelResponse)

    with _patch_sentinel():
        asyncio.run(_run())


def test_reset_to_turn_accepts_a_failed_turns_error_as_boundary(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id

        engine.session_mgr.save_events(
            sid,
            [
                {"role": "user", "content": "first"},
                {"role": "error", "content": "Session budget reached"},
                {"role": "user", "content": "second"},
                {"role": "assistant", "content": "second answer"},
            ],
        )
        engine.session_mgr.save_history(
            sid,
            [
                ModelRequest(parts=[UserPromptPart(content="first")]),
                ModelResponse(parts=[TextPart(content="Session budget reached")]),
                ModelRequest(parts=[UserPromptPart(content="second")]),
                ModelResponse(parts=[TextPart(content="second answer")]),
            ],
        )

        await engine.reset_to_turn(sid, 1)

        assert _without_timestamps(engine.session_mgr.load_events(sid)) == [
            {"role": "user", "content": "first"},
            {"role": "error", "content": "Session budget reached"},
        ]
        assert len(engine.session_mgr.load_history(sid)) == 2

    with _patch_sentinel():
        asyncio.run(_run())


def test_reset_to_turn_rejects_unknown_target(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)

        engine.session_mgr.save_events(
            sid,
            [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "world"},
            ],
        )

        with pytest.raises(UnknownTargetError, match="Unknown reset target"):
            await engine.reset_to_turn(sid, 99)

        assert sub.errors == []

    with _patch_sentinel():
        asyncio.run(_run())


def test_history_for_completed_turn_count_excludes_trailing_incomplete_request(tmp_path: Path, db_factory):
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)

    history = [
        ModelRequest(parts=[UserPromptPart(content="first")]),
        ModelResponse(parts=[TextPart(content="first answer")]),
        ModelRequest(parts=[UserPromptPart(content="second")]),
    ]

    assert engine._completed_model_turn_end_indexes(history) == [1]
    assert engine._history_for_completed_turn_count(history, 2) == history[:2]


def _finished_steps(user_input: str) -> list[Any]:
    """A turn that fetched once, then started a second call that never returned."""
    return [
        ModelRequest(parts=[UserPromptPart(content=user_input)]),
        ModelResponse(parts=[ToolCallPart(tool_name="exec", args={"command": "curl a"}, tool_call_id="call-1")]),
        ModelRequest(parts=[ToolReturnPart(tool_name="exec", content="page a", tool_call_id="call-1")]),
        ModelResponse(parts=[ToolCallPart(tool_name="exec", args={"command": "curl b"}, tool_call_id="call-2")]),
    ]


def _pending_return(history: list[Any]) -> ToolReturnPart:
    [part] = [
        p
        for m in history
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart) and p.tool_call_id == "call-2"
    ]
    return part


def test_failed_turn_keeps_finished_steps_and_continue_builds_on_them(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)

        async def _crashing_turn(user_input: str, *_args: Any, on_messages_snapshot: Any, **_kwargs: Any) -> Any:
            engine.session_mgr.append_events(sid, [{"role": "tool_call", "tool": "exec", "args": {}, "tool_id": "t-2"}])
            on_messages_snapshot(_finished_steps(user_input))
            raise RuntimeError("URL component 'query' too long\nsecond line with internals")

        seen_history: list[Any] = []

        async def _continue_turn(user_input: str, _deps: Any, message_history: list[Any], **_kwargs: Any) -> Any:
            seen_history.extend(message_history)
            return [*message_history, ModelRequest(parts=[UserPromptPart(content=user_input)])], "done", "", None

        for fake, prompt in ((_crashing_turn, "research"), (_continue_turn, "Continue.")):
            with patch("carapace.session.engine.run_agent_turn", new=fake):
                await engine.send_message(sid, TurnMessage(content=prompt))
                active = engine.get_active(sid)
                assert active is not None and active.agent_task is not None
                await active.agent_task

        returns = [p for m in seen_history if isinstance(m, ModelRequest) for p in m.parts]
        assert any(isinstance(p, ToolReturnPart) and p.content == "page a" for p in returns)
        failed = _pending_return(seen_history)
        assert failed.outcome == "failed"
        assert failed.content == (
            "The turn stopped on an unexpected error before this call completed: "
            "RuntimeError: URL component 'query' too long"
        )
        [tool_result] = [e for e in engine.session_mgr.load_events(sid) if e["role"] == "tool_result"]
        assert tool_result["tool_id"] == "t-2"
        assert tool_result["result"] == failed.content
        [error] = [e for e in engine.session_mgr.load_events(sid) if e["role"] == "error"]
        assert error["content"] == (
            "The turn stopped on an unexpected error: RuntimeError: URL component 'query' too long"
        )
        assert "Traceback" in error["traceback"]
        # A live client sees the same: the open call closed, the short error, the traceback beside it.
        assert [(r.tool_id, r.output) for r in sub.tool_results] == [("t-2", failed.content)]
        assert sub.errors == [error["content"]]
        assert sub.tracebacks == [error["traceback"]]

    with _patch_sentinel():
        asyncio.run(_run())


def test_a_turn_the_sandbox_died_under_tells_the_user_and_the_agent(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)
        died = SandboxDiedError("it ran out of memory", command="nix flake check", last_output="building")

        async def _dying_turn(user_input: str, *_args: Any, on_messages_snapshot: Any, **_kwargs: Any) -> Any:
            engine.session_mgr.append_events(sid, [{"role": "tool_call", "tool": "exec", "args": {}, "tool_id": "t-2"}])
            on_messages_snapshot(_finished_steps(user_input))
            raise died

        with patch("carapace.session.engine.run_agent_turn", new=_dying_turn):
            await engine.send_message(sid, TurnMessage(content="check"))
            active = engine.get_active(sid)
            assert active is not None and active.agent_task is not None
            await active.agent_task

        # The history is what the agent reads in the next turn.
        assert _pending_return(engine.session_mgr.load_history(sid)).content == died.agent_message
        events = engine.session_mgr.load_events(sid)
        assert [e["result"] for e in events if e["role"] == "tool_result"] == [died.agent_message]
        [error] = [e for e in events if e["role"] == "error"]
        assert error["content"] == str(died)
        assert "traceback" not in error
        assert sub.errors == [str(died)]

    with _patch_sentinel():
        asyncio.run(_run())


def test_cancelled_turn_keeps_finished_steps(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        engine.subscribe(sid, _FakeSubscriber())

        started = asyncio.Event()

        async def _hanging_turn(user_input: str, *_args: Any, on_messages_snapshot: Any, **_kwargs: Any) -> Any:
            started.set()
            try:
                await asyncio.sleep(999)
            finally:
                on_messages_snapshot(_finished_steps(user_input))

        with patch("carapace.session.engine.run_agent_turn", new=_hanging_turn):
            await engine.send_message(sid, TurnMessage(content="research"))
            await started.wait()
            await engine.submit_cancel(sid)

        history = engine.session_mgr.load_history(sid)
        assert any(isinstance(p, ToolReturnPart) and p.content == "page a" for m in history for p in m.parts)
        assert _pending_return(history).content == "Tool call was canceled because the turn ended before it completed."

    with _patch_sentinel():
        asyncio.run(_run())

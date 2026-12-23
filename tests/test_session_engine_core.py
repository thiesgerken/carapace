"""Core session engine tests unrelated to lifecycle retries and slash commands."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

import carapace.usage as usage_mod
from carapace.models.session import SessionFork, SessionOwner, TurnTrigger, VisibilityMove
from carapace.notifications.router import NotificationDeliveryResult
from carapace.sandbox.exec_scope import RunningExec, asking_exec
from carapace.sandbox.state import SessionSandboxSnapshot
from carapace.session import SessionEngine
from carapace.session.turns import BACKGROUND_NOTE
from carapace.session.types import ActiveSession, RunningToolCall
from carapace.usage import InputShapeRatios, LlmRequestLog, LlmRequestRecord, LlmRequestState, ModelUsage
from carapace.ws_models import ApprovalRequest, TurnMessage
from tests.model_entries import model_entry
from tests.session_helpers import (
    _drain_background_tasks,
    _FakeSubscriber,
    _make_engine,
    _patch_sentinel,
    _until,
    _without_timestamp,
    _without_timestamps,
)


def _domain_rows(engine: SessionEngine, sid: str) -> list[dict[str, Any]]:
    return [e for e in _without_timestamps(engine.session_mgr.load_events(sid)) if e.get("tool") == "proxy_domain"]


def test_a_domain_reviews_notices_and_the_users_decision_share_one_row(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = engine.session_mgr.create_session("user", user="thies").session_id
    active = engine.get_or_activate(sid)
    active.running_tool_calls["call-exec"] = RunningToolCall(tool_id="tool-1", started=0.0)
    notify = engine._make_domain_info_cb(active)
    running = RunningExec(session_id=sid, command="curl", domains=set(), credentials=set(), tool_call_id="call-exec")

    async def _review() -> None:
        with asking_exec(running):
            notify("example.com", "[sentinel] queued for batched review", "sentinel")
            notify("example.com", "[sentinel] reviewing", "sentinel")
            notify("example.com", "[user: allow]", "user", "allow", "go ahead")

    asyncio.run(_review())

    [row] = _domain_rows(engine, sid)
    assert row == {
        "role": "tool_call",
        "tool": "proxy_domain",
        "args": {"domain": "example.com"},
        "detail": "[user: allow]",
        "approval_source": "user",
        "approval_verdict": "allow",
        "approval_explanation": "go ahead",
        "parent_tool_id": "tool-1",
        "tool_id": row["tool_id"],
    }


def test_a_second_review_of_a_domain_gets_its_own_row(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = engine.session_mgr.create_session("user", user="thies").session_id
    notify = engine._make_domain_info_cb(engine.get_or_activate(sid))

    async def _reviews() -> None:
        for _exec in range(2):
            running = RunningExec(session_id=sid, command="curl", domains=set(), credentials=set(), tool_call_id=None)
            with asking_exec(running):
                notify("example.com", "[sentinel] reviewing", "sentinel")
                notify("example.com", "[sentinel: allow] fits", "sentinel", "allow", "fits")

    asyncio.run(_reviews())

    assert [row["approval_verdict"] for row in _domain_rows(engine, sid)] == ["allow", "allow"]


def test_domain_verdict_after_its_exec_ended_finishes_the_pending_card(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)

    sid = engine.session_mgr.create_session("user", user="thies").session_id
    active = engine.get_or_activate(sid)
    active.running_tool_calls["call-exec"] = RunningToolCall(tool_id="tool-exec", started=0.0)
    notify = engine._make_domain_info_cb(active)
    running = RunningExec(session_id=sid, command="curl", domains=set(), credentials=set(), tool_call_id="call-exec")

    async def _review() -> None:
        with asking_exec(running):
            notify("example.com", "[sentinel] reviewing", "sentinel")
            # The exec timed out during the review: its agent call is over when the verdict comes.
            active.running_tool_calls.clear()
            notify("example.com", "[sentinel: allow] looks fine", "sentinel", "allow", "looks fine")

    asyncio.run(_review())

    [card] = [e for e in engine.session_mgr.load_events(sid) if e["role"] == "tool_call"]
    assert card["approval_verdict"] == "allow"
    assert card["parent_tool_id"] == "tool-exec"


def test_fork_session_copies_transcript_and_security_context(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)

    source = engine.session_mgr.create_session(
        "automation",
        SessionOwner(kind="automation", id="nightly"),
        user="thies",
        private=True,
    )
    sid = source.session_id
    active = engine.get_or_activate(sid)
    active.state.title = "Original title"
    active.state.attributes.private = True
    active.state.attributes.archived = True
    active.state.attributes.pinned = True
    active.state.attributes.favorite = True
    active.state.approved_operations = ["exec"]
    active.state.knowledge_last_archive_path = "sessions/archive.json"
    active.state.knowledge_last_commit_trigger = "manual"
    active.state.knowledge_last_committed_at = datetime.now(tz=UTC)
    engine.session_mgr.save_state(active.state)
    engine.session_mgr.save_usage(
        sid,
        usage_mod.UsageTracker(models={"anthropic:test": ModelUsage(input_tokens=11, output_tokens=7)}),
    )
    engine.session_mgr.save_sandbox_snapshot(
        sid,
        SessionSandboxSnapshot(runtime="kubernetes", status="scaled_down", storage_present=True),
    )
    engine.session_mgr.append_events(
        sid,
        [
            {"role": "user", "content": "first"},
            {"role": "tool_call", "tool": "read", "args": {"path": "README.md"}, "detail": "reading"},
            {"role": "assistant", "content": "reply one"},
            {"role": "user", "content": "second"},
            {"role": "assistant", "content": "reply two"},
        ],
    )
    engine.session_mgr.save_history(
        sid,
        [
            ModelRequest(parts=[UserPromptPart(content="first")]),
            ModelResponse(parts=[TextPart(content="reply one")]),
            ModelRequest(parts=[UserPromptPart(content="second")]),
            ModelResponse(parts=[TextPart(content="reply two")]),
        ],
    )

    forked = engine.fork_session(sid, event_index=2)

    assert forked.session_id != sid
    # The user forks, so an automation run's fork is the user's session.
    assert (forked.origin, forked.owner) == ("user", None)
    assert forked.title == "Original title (Copy)"
    assert forked.attributes.private is True
    assert forked.attributes.archived is False
    assert forked.attributes.pinned is False
    assert forked.attributes.favorite is False
    assert forked.approved_operations == ["exec"]
    assert forked.knowledge_last_committed_at is None
    assert forked.knowledge_last_archive_path is None
    assert forked.knowledge_last_commit_trigger is None
    assert forked.forked_from == SessionFork(session_id=sid, event_count=3)
    assert _without_timestamps(engine.session_mgr.load_events(forked.session_id)) == [
        {"role": "user", "content": "first"},
        {"role": "tool_call", "tool": "read", "args": {"path": "README.md"}, "detail": "reading"},
        {"role": "assistant", "content": "reply one"},
    ]
    forked_history = engine.session_mgr.load_history(forked.session_id)
    assert len(forked_history) == 2
    assert isinstance(forked_history[0], ModelRequest)
    assert isinstance(forked_history[1], ModelResponse)
    assert forked_history[0].parts[0].content == "first"
    response_part = forked_history[1].parts[0]
    assert isinstance(response_part, TextPart)
    assert response_part.content == "reply one"
    assert engine.session_mgr.load_meta(forked.session_id).user == "thies"
    assert engine.session_mgr.load_usage(forked.session_id).models == {}
    assert engine.session_mgr.load_sandbox_snapshot(forked.session_id) is None
    assert len(engine.session_mgr.load_events(sid)) == 5


def test_fork_at_partial_assistant_rebuilds_cut_turn(tmp_path: Path, db_factory) -> None:
    """Forking at an intermediate (partial) assistant keeps the turn's events up to the cut and
    rebuilds a model history ending on that narration — the basis for continuing mid-turn."""
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = engine.session_mgr.create_session("user", user="thies").session_id
    engine.get_or_activate(sid)
    engine.session_mgr.append_events(
        sid,
        [
            {"role": "user", "content": "do it"},
            {"role": "tool_call", "tool": "read", "args": {"path": "a.txt"}, "detail": "reading", "tool_id": "c1"},
            {"role": "tool_result", "tool": "read", "result": "contents", "exit_code": 0, "tool_id": "c1"},
            {"role": "assistant", "content": "let me look closer", "partial": True},
            {"role": "tool_call", "tool": "exec", "args": {"command": "ls"}, "detail": "run", "tool_id": "c2"},
            {"role": "tool_result", "tool": "exec", "result": "ok", "exit_code": 0, "tool_id": "c2"},
            {"role": "assistant", "content": "all done"},
        ],
    )
    engine.session_mgr.save_history(
        sid,
        [
            ModelRequest(parts=[UserPromptPart(content="do it")]),
            ModelResponse(parts=[ToolCallPart(tool_name="read", args={"path": "a.txt"}, tool_call_id="c1")]),
            ModelRequest(parts=[ToolReturnPart(tool_name="read", content="contents", tool_call_id="c1")]),
            ModelResponse(parts=[TextPart(content="let me look closer")]),
            ModelResponse(parts=[ToolCallPart(tool_name="exec", args={"command": "ls"}, tool_call_id="c2")]),
            ModelRequest(parts=[ToolReturnPart(tool_name="exec", content="ok", tool_call_id="c2")]),
            ModelResponse(parts=[TextPart(content="all done")]),
        ],
    )

    forked = engine.fork_session(sid, event_index=3)

    assert _without_timestamps(engine.session_mgr.load_events(forked.session_id)) == [
        {"role": "user", "content": "do it"},
        {"role": "tool_call", "tool": "read", "args": {"path": "a.txt"}, "detail": "reading", "tool_id": "c1"},
        {"role": "tool_result", "tool": "read", "result": "contents", "exit_code": 0, "tool_id": "c1"},
        {"role": "assistant", "content": "let me look closer", "partial": True},
    ]
    history = engine.session_mgr.load_history(forked.session_id)
    # user prompt, the read tool call/return pair, then the intermediate narration — ending here.
    assert len(history) == 4
    assert isinstance(history[0], ModelRequest) and history[0].parts[0].content == "do it"
    last = history[-1]
    assert isinstance(last, ModelResponse)
    assert isinstance(last.parts[0], TextPart) and last.parts[0].content == "let me look closer"


def _seed_two_turn_session(engine: Any) -> str:
    sid = engine.session_mgr.create_session("user", user="thies").session_id
    engine.get_or_activate(sid)
    engine.session_mgr.append_events(
        sid,
        [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "reply one"},
            {"role": "user", "content": "second"},
            {"role": "assistant", "content": "reply two"},
        ],
    )
    engine.session_mgr.save_history(
        sid,
        [
            ModelRequest(parts=[UserPromptPart(content="first")]),
            ModelResponse(parts=[TextPart(content="reply one")]),
            ModelRequest(parts=[UserPromptPart(content="second")]),
            ModelResponse(parts=[TextPart(content="reply two")]),
        ],
    )
    engine.session_mgr.save_llm_request_log(
        sid,
        LlmRequestLog(
            records=[
                LlmRequestRecord(
                    ts=datetime.now(tz=UTC),
                    source="agent",
                    input_tokens=4321,
                    input_shape=InputShapeRatios(system=0.5, user=0.3, assistant=0.2),
                )
            ]
        ),
    )
    return sid


@pytest.mark.anyio
async def test_reset_to_user_message_cuts_after_prompt(tmp_path: Path, db_factory) -> None:
    """Resetting at a user message keeps the conversation through that prompt (dropping its
    response), so the user can amend and re-run by sending a follow-up."""
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = _seed_two_turn_session(engine)

    await engine.reset_to_turn(sid, 2)  # the "second" user prompt

    assert _without_timestamps(engine.session_mgr.load_events(sid)) == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply one"},
        {"role": "user", "content": "second"},
    ]
    history = engine.session_mgr.load_history(sid)
    assert len(history) == 3
    last = history[-1]
    assert isinstance(last, ModelRequest)
    assert isinstance(last.parts[0], UserPromptPart)
    assert last.parts[0].content == "second"


def test_fork_of_a_fork_comes_from_its_direct_source(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = _seed_two_turn_session(engine)
    fork = engine.fork_session(sid, event_index=3)
    engine.get_or_activate(fork.session_id)

    fork_of_fork = engine.fork_session(fork.session_id, event_index=1)

    assert fork_of_fork.forked_from == SessionFork(session_id=fork.session_id, event_count=2)


@pytest.mark.anyio
async def test_resetting_a_fork_into_its_inherited_events_trims_its_origin(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = _seed_two_turn_session(engine)
    fork_id = engine.fork_session(sid, event_index=3).session_id

    await engine.reset_to_turn(fork_id, 1)

    state = engine.session_mgr.load_state(fork_id)
    assert state is not None
    assert state.forked_from == SessionFork(session_id=sid, event_count=2)


def test_fork_at_tip_copies_context_distribution(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = _seed_two_turn_session(engine)

    forked = engine.fork_session(sid, event_index=3)

    log = engine.session_mgr.load_llm_request_log(forked.session_id)
    assert [r.input_tokens for r in log.records] == [4321]
    assert log.records[0].input_shape is not None
    # Usage/cost stay empty — only the context shape is inherited.
    assert engine.session_mgr.load_usage(forked.session_id).models == {}


def test_fork_before_tip_leaves_context_distribution_empty(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = _seed_two_turn_session(engine)

    forked = engine.fork_session(sid, event_index=1)

    assert engine.session_mgr.load_llm_request_log(forked.session_id).records == []


def test_fork_session_normalizes_unattended_history_when_becoming_attended(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)

    source = engine.session_mgr.create_session("user", user="thies", unattended=True)
    sid = source.session_id
    engine.get_or_activate(sid)
    engine.session_mgr.append_events(
        sid,
        [
            {"role": "user", "content": "run on your own"},
            {"role": "assistant", "content": "completed"},
        ],
    )
    engine.session_mgr.save_history(
        sid,
        [
            ModelRequest(parts=[UserPromptPart(content="run on your own")]),
            ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="task_done",
                        args={"result": "completed"},
                        tool_call_id="done-1",
                    )
                ]
            ),
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="task_done",
                        content="Final result processed.",
                        tool_call_id="done-1",
                    )
                ]
            ),
        ],
    )

    forked = engine.fork_session(sid, event_index=1, unattended=False)

    assert forked.attributes.unattended is False
    forked_history = engine.session_mgr.load_history(forked.session_id)
    assert len(forked_history) == 2
    assert isinstance(forked_history[1], ModelResponse)
    response_part = forked_history[1].parts[0]
    assert isinstance(response_part, TextPart)
    assert response_part.content == "completed"


def test_fork_session_normalizes_unattended_history_with_thinking_parts(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)

    source = engine.session_mgr.create_session("user", user="thies", unattended=True)
    sid = source.session_id
    engine.get_or_activate(sid)
    engine.session_mgr.append_events(
        sid,
        [
            {"role": "user", "content": "run on your own"},
            {"role": "assistant", "content": "completed"},
        ],
    )
    engine.session_mgr.save_history(
        sid,
        [
            ModelRequest(parts=[UserPromptPart(content="run on your own")]),
            ModelResponse(
                parts=[
                    ThinkingPart(content="working through result"),
                    ToolCallPart(
                        tool_name="task_done",
                        args={"result": "completed"},
                        tool_call_id="done-1",
                    ),
                ]
            ),
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="task_done",
                        content="Final result processed.",
                        tool_call_id="done-1",
                    )
                ]
            ),
        ],
    )

    forked = engine.fork_session(sid, event_index=1, unattended=False)

    forked_history = engine.session_mgr.load_history(forked.session_id)
    assert len(forked_history) == 2
    assert isinstance(forked_history[1], ModelResponse)
    response_part = forked_history[1].parts[0]
    assert isinstance(response_part, TextPart)
    assert response_part.content == "completed"


def test_a_fork_of_a_background_session_starts_in_the_foreground(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    source = engine.session_mgr.create_session("user", user="thies", visibility="background")
    engine.session_mgr.append_events(
        source.session_id, [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    )
    engine.session_mgr.save_history(
        source.session_id,
        [ModelRequest(parts=[UserPromptPart(content="hi")]), ModelResponse(parts=[TextPart(content="hello")])],
    )

    forked = engine.fork_session(source.session_id, event_index=1)

    assert forked.visibility == "foreground"
    assert engine.session_mgr.load_state(forked.session_id).visibility == "foreground"


def test_a_move_leaves_an_event_line_and_tells_the_open_chat(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        with _patch_sentinel():
            engine = _make_engine(tmp_path, session_factory=db_factory)

        sid = engine.session_mgr.create_session("user", user="thies").session_id
        engine.session_mgr.append_events(sid, [{"role": "user", "content": "hi"}])
        engine.get_or_activate(sid)
        subscriber = _FakeSubscriber()
        engine.subscribe(sid, subscriber)

        await engine.set_visibility(sid, "background", actor="user")
        await engine.set_visibility(sid, "background", actor="user")  # already there: nothing happens

        events = engine.session_mgr.load_events(sid)
        assert [_without_timestamp(event) for event in events[1:]] == [
            {"role": "visibility", "visibility": "background", "actor": "user", "reason": None, "cause": None}
        ]
        assert [(c.visibility, c.actor, c.event_index) for c in subscriber.visibility_changes] == [
            ("background", "user", 1)
        ]
        assert engine.session_mgr.load_state(sid).visibility == "background"
        assert engine.get_or_activate(sid).state.visibility == "background"

    asyncio.run(_run())


def test_handle_token_chunk_broadcasts(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        with _patch_sentinel():
            engine = _make_engine(tmp_path, session_factory=db_factory)

        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        subscriber = _FakeSubscriber()
        engine.subscribe(sid, subscriber)

        await engine._handle_token_chunk(active, "hello")

        assert subscriber.token_chunks == ["hello"]

    asyncio.run(_run())


async def test_a_broadcast_reaches_all_subscribers_at_once(tmp_path: Path, db_factory) -> None:
    """One after another, every client that stopped reading would add its own timeout."""
    both = asyncio.Barrier(2)

    class _WaitsForTheOther(_FakeSubscriber):
        async def on_token(self, content: str) -> None:
            await both.wait()
            await super().on_token(content)

    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = engine.session_mgr.create_session("user", user="thies").session_id
    subscribers = [_WaitsForTheOther(), _WaitsForTheOther()]
    for subscriber in subscribers:
        engine.subscribe(sid, subscriber)

    async with asyncio.timeout(5):
        await engine._handle_token_chunk(engine.get_or_activate(sid), "hello")

    assert [subscriber.token_chunks for subscriber in subscribers] == [["hello"], ["hello"]]


async def test_a_broadcast_to_clients_that_read_lets_nothing_run_in_between(tmp_path: Path, db_factory) -> None:
    """The engine changes its state around a broadcast and must not be seen halfway through."""
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = engine.session_mgr.create_session("user", user="thies").session_id
    engine.subscribe(sid, _FakeSubscriber())
    engine.subscribe(sid, _FakeSubscriber())
    ran: list[str] = []
    asyncio.get_running_loop().call_soon(ran.append, "something else")

    await engine._handle_token_chunk(engine.get_or_activate(sid), "hello")

    assert ran == []


def test_handle_thinking_token_chunk_updates_buffer_and_broadcasts(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        with _patch_sentinel():
            engine = _make_engine(tmp_path, session_factory=db_factory)

        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        subscriber = _FakeSubscriber()
        engine.subscribe(sid, subscriber)
        llm_state = LlmRequestState(
            request_id="req-thinking", source="agent", started_at=datetime.now(tz=UTC), phase="thinking"
        )

        with patch("carapace.session.engine.current_llm_request_state", return_value=llm_state):
            await engine._handle_thinking_token_chunk(active, "ponder")

        assert subscriber.thinking_chunks == ["ponder"]
        assert active.llm_request_thinking == {"req-thinking": "ponder"}

    asyncio.run(_run())


def test_truncate_incomplete_events_keeps_completed_user_approved_exec(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)

    sid = engine.session_mgr.create_session("user", user="thies").session_id

    reviewing_tool_id = engine._record_tool_call_event(
        sid,
        tool="exec",
        args={"command": "ls"},
        detail="[sentinel] reviewing",
        approval_source="sentinel",
    )
    escalated_tool_id = engine._record_tool_call_event(
        sid,
        tool="exec",
        args={"command": "ls"},
        detail="[sentinel: escalate] needs approval",
        approval_source="sentinel",
        approval_verdict="escalate",
        approval_explanation="needs approval",
        update_tool_id=reviewing_tool_id,
    )
    approved_tool_id = engine._record_tool_call_event(
        sid,
        tool="exec",
        args={"command": "ls"},
        detail="[user approved]",
        approval_source="user",
        approval_verdict="allow",
        approval_explanation="user approved",
        update_tool_id=reviewing_tool_id,
    )

    assert reviewing_tool_id == escalated_tool_id == approved_tool_id

    engine.session_mgr.append_events(
        sid,
        [
            {
                "role": "tool_result",
                "tool": "exec",
                "result": "ok",
                "exit_code": 0,
                "tool_id": approved_tool_id,
            },
            {
                "role": "tool_call",
                "tool": "exec",
                "args": {"command": "pwd"},
                "detail": "",
                "approval_source": None,
                "approval_verdict": None,
                "approval_explanation": None,
                "tool_id": "later-exec",
            },
        ],
    )

    truncated = engine._truncate_incomplete_events(engine.session_mgr.load_events(sid))

    assert all("timestamp" in event for event in truncated)
    assert _without_timestamps(truncated) == [
        {
            "role": "tool_call",
            "tool": "exec",
            "args": {"command": "ls", "title": None},
            "detail": "[user approved]",
            "approval_source": "user",
            "approval_verdict": "allow",
            "approval_explanation": "user approved",
            "tool_id": approved_tool_id,
        },
        {
            "role": "tool_result",
            "tool": "exec",
            "result": "ok",
            "exit_code": 0,
            "tool_id": approved_tool_id,
        },
    ]


def test_available_model_entries_override_default_with_metadata(tmp_path: Path, db_factory):
    """``available_models`` lists every selectable model; duplicate id keeps last row metadata."""
    from carapace.config import build_config
    from carapace.models.config import AgentConfig

    agent = AgentConfig(
        model="anthropic:alpha",
        sentinel_model="anthropic:beta",
        title_model="anthropic:gamma",
        available_models=[
            model_entry("anthropic:alpha", max_input_tokens=424242),
            model_entry("anthropic:beta"),
            model_entry("anthropic:gamma"),
        ],
    )
    config = build_config(tmp_path).model_copy(update={"agent": agent})
    engine = _make_engine(tmp_path, session_factory=db_factory, config=config)
    by_id = {e.model_id: e for e in engine.available_model_entries}
    assert by_id["anthropic:alpha"].max_input_tokens == 424242
    ids = [e.model_id for e in engine.available_model_entries]
    assert ids == sorted(ids)


def test_every_subscriber_sees_the_user_message(tmp_path: Path, db_factory):

    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id
        active = engine.get_or_activate(sid)

        sub_a = _FakeSubscriber()
        sub_b = _FakeSubscriber()
        engine.subscribe(sid, sub_a)
        engine.subscribe(sid, sub_b)

        async def _noop_turn(*_a: Any, **_kw: Any) -> tuple[list[Any], str, str, None]:
            return [], "ok", "", None

        with patch("carapace.agent.loop.run_agent_turn", new=_noop_turn):
            await engine.send_message(sid, TurnMessage(content="hi"))
            await _until(lambda: sub_a.user_messages and sub_b.user_messages)

        assert sub_a.user_messages == ["hi"]
        assert sub_b.user_messages == ["hi"]
        await _drain_background_tasks(active)

    with _patch_sentinel():
        asyncio.run(_run())


_DIGEST_TRIGGER = TurnTrigger(
    automation_id="digest",
    automation_name="Daily digest",
    kind="cron",
    triggered_at=datetime(2026, 12, 6, 7, tzinfo=UTC),
)


def test_a_triggered_turn_carries_its_trigger_and_the_model_still_gets_the_prompt(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session(
            "automation", SessionOwner(kind="automation", id="digest"), user="thies"
        ).session_id
        active = engine.get_or_activate(sid)
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)
        prompts: list[list[str]] = []

        async def _noop_turn(turn_prompts: list[str], *_a: Any, **_kw: Any) -> tuple[list[Any], str, str, None]:
            prompts.append(turn_prompts)
            return [], "ok", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_noop_turn):
            await engine.send_message(
                sid, TurnMessage(content="This is an invocation of automation `digest`.", trigger=_DIGEST_TRIGGER)
            )
            await _until(lambda: prompts)

        assert prompts == [["This is an invocation of automation `digest`."]]
        assert sub.user_message_triggers == [_DIGEST_TRIGGER]
        user_event = engine.session_mgr.load_events(sid)[0]
        assert user_event["content"] == "This is an invocation of automation `digest`."
        assert TurnTrigger.model_validate(user_event["trigger"]) == _DIGEST_TRIGGER
        await _drain_background_tasks(active)

    with _patch_sentinel():
        asyncio.run(_run())


@pytest.mark.parametrize("visibility", ["foreground", "background"])
def test_a_triggered_turn_in_the_background_tells_the_agent_so(tmp_path: Path, db_factory, visibility: str):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("automation", user="thies", visibility=visibility).session_id
        active = engine.get_or_activate(sid)
        prompts: list[list[str]] = []

        async def _noop_turn(turn_prompts: list[str], *_a: Any, **_kw: Any) -> tuple[list[Any], str, str, None]:
            prompts.append(turn_prompts)
            return [], "ok", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_noop_turn):
            await engine.send_message(sid, TurnMessage(content="Sort my mail.", trigger=_DIGEST_TRIGGER))
            await _until(lambda: prompts)
            await engine.send_message(sid, TurnMessage(content="And now?"))
            await _until(lambda: len(prompts) == 2)

        note = BACKGROUND_NOTE if visibility == "background" else ""
        # Only triggered turns get it, and the user's bubble never does.
        assert prompts == [[f"Sort my mail.{note}"], ["And now?"]]
        assert engine.session_mgr.load_events(sid)[0]["content"] == "Sort my mail."
        await _drain_background_tasks(active)

    with _patch_sentinel():
        asyncio.run(_run())


_SYSTEM_FORWARD = VisibilityMove(actor="system", reason=None, cause="needs_approval")


def _engine_with_background_session(tmp_path: Path, db_factory) -> tuple[SessionEngine, ActiveSession]:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = engine.session_mgr.create_session("user", user="thies", visibility="background").session_id
    return engine, engine.get_or_activate(sid)


def test_a_waiting_request_brings_a_background_session_forward_and_back(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine, active = _engine_with_background_session(tmp_path, db_factory)

        active.pending_escalations.append({"request_id": "r1", "kind": "domain_access", "domain": "example.com"})
        await engine.request_opened(active)
        assert (active.state.visibility, active.state.latest_move) == ("foreground", _SYSTEM_FORWARD)

        active.pending_escalations.clear()
        await engine.requests_closed(active)
        assert (active.state.visibility, active.state.latest_move) == (
            "background",
            VisibilityMove(actor="system", reason=None, cause=None),
        )
        events = engine.session_mgr.load_events(active.state.session_id)
        visibility_events = [e for e in events if e["role"] == "visibility"]
        assert [(e["visibility"], e["actor"], e["cause"]) for e in visibility_events] == [
            ("foreground", "system", "needs_approval"),
            ("background", "system", None),
        ]

    asyncio.run(_run())


def test_the_agent_calling_for_the_user_takes_over_a_system_forward(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine, active = _engine_with_background_session(tmp_path, db_factory)
        sid = active.state.session_id
        active.pending_approval_requests.append({"tool_call_id": "c1"})
        await engine.request_opened(active)

        # Already in the foreground, but the agent's reason is a call for the user of its own.
        await engine.set_visibility(sid, "foreground", actor="agent", reason="Your invoice needs a look")
        active.pending_approval_requests.clear()
        await engine.requests_closed(active)

        assert (active.state.visibility, active.state.latest_move) == (
            "foreground",
            VisibilityMove(actor="agent", reason="Your invoice needs a look", cause=None),
        )
        assert engine.session_mgr.load_events(sid)[-1]["reason"] == "Your invoice needs a look"

    asyncio.run(_run())


def test_a_session_the_user_sent_back_stays_back_while_its_requests_are_answered(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine, active = _engine_with_background_session(tmp_path, db_factory)
        sid = active.state.session_id
        active.pending_approval_requests.extend([{"tool_call_id": "c1"}, {"tool_call_id": "c2"}])
        await engine.request_opened(active)

        await engine.set_visibility(sid, "background", actor="user")
        active.pending_approval_requests.pop()
        await engine.requests_closed(active)
        active.pending_approval_requests.clear()
        await engine.requests_closed(active)

        assert (active.state.visibility, active.state.latest_move) == (
            "background",
            VisibilityMove(actor="user", reason=None, cause=None),
        )

    asyncio.run(_run())


def test_a_restart_sends_back_what_its_lost_requests_brought_forward(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine, active = _engine_with_background_session(tmp_path, db_factory)
        sid = active.state.session_id
        await engine._send_approval_request(
            active, sid, ApprovalRequest(tool_call_id="c1", tool="exec", args={}, explanation="pause")
        )
        assert engine.session_mgr.load_state(sid).visibility == "foreground"

        with _patch_sentinel():
            restarted = _make_engine(tmp_path, session_factory=db_factory)
        restarted.close_orphaned_approval_requests()

        assert restarted.session_mgr.load_state(sid).visibility == "background"

    asyncio.run(_run())


def test_retry_latest_turn_keeps_the_trigger(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session(
            "automation", SessionOwner(kind="automation", id="digest"), user="thies"
        ).session_id
        engine.get_or_activate(sid)
        engine.session_mgr.append_events(
            sid,
            [
                {"role": "user", "content": "digest prompt", "trigger": _DIGEST_TRIGGER.model_dump(mode="json")},
                {"role": "assistant", "content": "ok"},
            ],
        )
        engine._start_turn = AsyncMock()
        engine._rewrite_session_transcript = lambda *_a, **_k: None

        await engine.retry_latest_turn(sid)

        assert [m.trigger for m in engine._start_turn.await_args.args[1]] == [_DIGEST_TRIGGER]

    with _patch_sentinel():
        asyncio.run(_run())


def test_submit_message_clears_pending_turn_notifications(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        engine._notification_router = AsyncMock()
        engine._notification_router.clear_notifications = AsyncMock(
            return_value=type("Delivery", (), {"delivered_subscription_ids": {"sub-1"}})()
        )
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id
        active = engine.get_or_activate(sid)
        active.pending_notifications = {"done:test:1:attended_turn_completed": {"sub-1"}}

        async def _noop_run_turn(*_args: Any, **_kwargs: Any) -> None:
            return None

        engine._run_turn = _noop_run_turn  # type: ignore[method-assign]

        await engine.send_message(sid, TurnMessage(content="hello"))
        await asyncio.sleep(0)

        engine._notification_router.clear_notifications.assert_awaited_once_with(
            session_id=sid,
            notif_id="done:test:1:attended_turn_completed",
            subscription_ids={"sub-1"},
        )
        assert active.pending_notifications == {}

    with _patch_sentinel():
        asyncio.run(_run())


def test_escalation_callback_dispatches_and_clears_notification(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        engine._notification_router = AsyncMock()
        engine._notification_router.dispatch_escalation = AsyncMock(
            return_value=type("Delivery", (), {"delivered_subscription_ids": {"sub-1"}})()
        )
        engine._notification_router.clear_notifications = AsyncMock(
            return_value=type("Delivery", (), {"delivered_subscription_ids": {"sub-1"}})()
        )
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        callback = engine._make_escalation_cb(active)

        task = asyncio.create_task(callback(sid, "example.com", {"kind": "domain_access", "command": "curl"}))
        await asyncio.sleep(0)

        engine._notification_router.dispatch_escalation.assert_awaited_once()
        pending = active.pending_escalations[0]
        await engine.submit_approval(
            sid, type("Resp", (), {"request_id": pending["request_id"], "decision": "allow", "message": None})()
        )
        result = await task

        assert result.allowed is True
        engine._notification_router.clear_notifications.assert_awaited_once_with(
            session_id=sid,
            notif_id=f"esc:{sid}:{pending['request_id']}",
            subscription_ids={"sub-1"},
        )
        assert active.pending_notifications == {}

    with _patch_sentinel():
        asyncio.run(_run())


def test_finalize_answered_turn_dispatches_attended_notification(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        engine._notification_router = AsyncMock()
        engine._notification_router.dispatch_turn_outcome = AsyncMock(
            return_value=type("Delivery", (), {"delivered_subscription_ids": {"sub-1"}})()
        )
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        engine.session_mgr.append_events(sid, [{"role": "user", "content": "hello"}])

        await engine._finalize_answered_turn(
            active, sid, [], "done", "thinking", turn_id="t1", turn_event_start=0, opened_by_user=True
        )

        engine._notification_router.dispatch_turn_outcome.assert_awaited_once_with(
            session_id=sid,
            assistant_event_index=1,
            event_index=0,
            kind="attended_turn_completed",
            title="Session Update",
            body="done",
        )
        assert active.pending_notifications == {f"done:{sid}:1:attended_turn_completed": {"sub-1"}}
        await _drain_background_tasks(active)

    with _patch_sentinel():
        asyncio.run(_run())


def test_an_unattended_turn_the_agent_reports_failed_sends_the_failure_push(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        engine._notification_router = AsyncMock()
        engine._notification_router.dispatch_turn_outcome = AsyncMock(
            return_value=type("Delivery", (), {"delivered_subscription_ids": {"sub-1"}})()
        )
        sid = engine.session_mgr.create_session("user", user="thies", unattended=True).session_id
        active = engine.get_or_activate(sid)
        # Unlike a completed turn, a failed one pushes even after its agent asked for attention.
        active.asked_for_attention = True
        engine.session_mgr.append_events(sid, [{"role": "user", "content": "run"}])

        await engine._finalize_answered_turn(
            active,
            sid,
            [],
            "The mailbox was unreachable.",
            "",
            final_status="warning",
            turn_id="t1",
            turn_event_start=0,
            opened_by_user=False,
        )

        engine._notification_router.dispatch_turn_outcome.assert_awaited_once_with(
            session_id=sid,
            assistant_event_index=1,
            event_index=1,
            kind="unattended_turn_failed",
            title="Automation Failed",
            body="The mailbox was unreachable.",
        )
        await _drain_background_tasks(active)

    with _patch_sentinel():
        asyncio.run(_run())


def test_a_turn_in_a_background_session_sends_no_outcome_notification(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        engine._notification_router = AsyncMock()
        for unattended in (False, True):
            sid = engine.session_mgr.create_session(
                "user", user="thies", visibility="background", unattended=unattended
            ).session_id
            active = engine.get_or_activate(sid)
            engine.session_mgr.append_events(sid, [{"role": "user", "content": "sort my mail"}])

            await engine._finalize_answered_turn(
                active, sid, [], "done", "", turn_id="t1", turn_event_start=0, opened_by_user=False
            )
            await engine._finalize_failed_turn(
                active, sid, ["sort my mail"], turn_id="t2", turn_event_start=0, terminal_message="IMAP login failed"
            )
            await _drain_background_tasks(active)

        engine._notification_router.dispatch_turn_outcome.assert_not_awaited()

    with _patch_sentinel():
        asyncio.run(_run())


def _foreground_router(subscriptions: set[str] | None = None) -> AsyncMock:
    """A router whose came-forward push reaches *subscriptions* (default: one), and whose clears reach them too."""
    reached = {"sub-1"} if subscriptions is None else subscriptions
    delivery = NotificationDeliveryResult(attempted_subscription_ids=reached, delivered_subscription_ids=reached)
    router = AsyncMock()
    router.dispatch_foreground = AsyncMock(return_value=delivery)
    router.clear_notifications = AsyncMock(return_value=delivery)
    return router


def test_a_call_for_attention_pushes_once_unless_another_push_announces_it(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        engine._notification_router = router = _foreground_router()
        state = engine.session_mgr.create_session("user", user="thies", visibility="background")
        state.title = "Mail triage"
        engine.session_mgr.save_state(state)
        sid = state.session_id
        active = engine.get_or_activate(sid)
        last_event = lambda: len(engine.session_mgr.load_events(sid)) - 1  # noqa: E731

        # The user's own moves push nothing.
        await engine.set_visibility(sid, "foreground", actor="user")
        await engine.set_visibility(sid, "background", actor="user")
        router.dispatch_foreground.assert_not_awaited()

        # An escalation announces itself with its own push: carapace's move for it adds none.
        active.pending_escalations.append({"request_id": "r1", "kind": "domain_access"})
        await engine.set_visibility(sid, "foreground", actor="system", cause="needs_approval")
        router.dispatch_foreground.assert_not_awaited()
        active.pending_escalations.clear()
        await engine.set_visibility(sid, "background", actor="system")

        # A plain tool approval has no push of its own, so carapace's move announces it.
        await engine.set_visibility(sid, "foreground", actor="system", cause="needs_approval")
        approval_move = last_event()
        router.dispatch_foreground.assert_awaited_once_with(
            session_id=sid, event_index=last_event(), title="Mail triage", reason="Needs approval"
        )

        # The agent asking in a session that is already in the foreground pushes too.
        router.dispatch_foreground.reset_mock()
        await engine.set_visibility(
            sid, "foreground", actor="agent", reason="The plumber's invoice needs your approval"
        )
        router.dispatch_foreground.assert_awaited_once_with(
            session_id=sid,
            event_index=last_event(),
            title="Mail triage",
            reason="The plumber's invoice needs your approval",
        )
        assert active.pending_notifications == {
            f"fg:{sid}:{approval_move}": {"sub-1"},
            f"fg:{sid}:{last_event()}": {"sub-1"},
        }
        assert active.asked_for_attention
        await _drain_background_tasks(active)

    with _patch_sentinel():
        asyncio.run(_run())


def test_a_call_for_attention_no_device_wants_leaves_the_completion_push(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        # Every device switched session_foreground off: nothing was attempted.
        engine._notification_router = _foreground_router(set())
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)

        await engine.set_visibility(sid, "foreground", actor="agent", reason="Which garage should I book?")

        assert not active.asked_for_attention
        await _drain_background_tasks(active)

    with _patch_sentinel():
        asyncio.run(_run())


def test_the_approval_push_is_cleared_when_carapace_sends_the_session_back(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        engine._notification_router = router = _foreground_router()
        sid = engine.session_mgr.create_session("user", user="thies", visibility="background").session_id
        active = engine.get_or_activate(sid)

        await engine.set_visibility(sid, "foreground", actor="system", cause="needs_approval")
        notif_id = f"fg:{sid}:{len(engine.session_mgr.load_events(sid)) - 1}"
        assert active.pending_notifications == {notif_id: {"sub-1"}}

        await engine.set_visibility(sid, "background", actor="system")

        router.clear_notifications.assert_awaited_once_with(
            session_id=sid, notif_id=notif_id, subscription_ids={"sub-1"}
        )
        assert active.pending_notifications == {}
        assert active.approval_notification is None
        await _drain_background_tasks(active)

    with _patch_sentinel():
        asyncio.run(_run())


def test_a_turn_that_asked_for_attention_ends_without_a_second_push(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        engine._notification_router = AsyncMock()
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        engine.session_mgr.append_events(sid, [{"role": "user", "content": "sort my mail"}])
        active.asked_for_attention = True

        await engine._finalize_answered_turn(
            active, sid, [], "done", "", turn_id="t1", turn_event_start=0, opened_by_user=True
        )

        engine._notification_router.dispatch_turn_outcome.assert_not_awaited()
        await _drain_background_tasks(active)

    with _patch_sentinel():
        asyncio.run(_run())


def test_finalize_successful_automation_turn_links_attended_notification_to_the_answer(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        engine._notification_router = AsyncMock()
        engine._notification_router.dispatch_turn_outcome = AsyncMock(
            return_value=type("Delivery", (), {"delivered_subscription_ids": set()})()
        )
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        engine.session_mgr.append_events(
            sid,
            [{"role": "user", "content": "This is an invocation of automation"}, {"role": "tool_call", "tool": "exec"}],
        )

        await engine._finalize_answered_turn(
            active, sid, [], "digest", "", turn_id="t1", turn_event_start=0, opened_by_user=False
        )

        kwargs = engine._notification_router.dispatch_turn_outcome.await_args.kwargs
        assert (kwargs["kind"], kwargs["event_index"]) == ("attended_turn_completed", 2)
        await _drain_background_tasks(active)

    with _patch_sentinel():
        asyncio.run(_run())


def test_finalize_answered_turn_without_answer_sends_no_notification(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        engine._notification_router = AsyncMock()
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        engine.session_mgr.append_events(sid, [{"role": "user", "content": "hello"}])

        await engine._finalize_answered_turn(
            active, sid, [], "", "", turn_id="t1", turn_event_start=0, opened_by_user=True
        )

        engine._notification_router.dispatch_turn_outcome.assert_not_awaited()
        last_event = engine.session_mgr.load_events(sid)[-1]
        assert (last_event["role"], last_event["content"]) == ("assistant", "")
        await _drain_background_tasks(active)

    with _patch_sentinel():
        asyncio.run(_run())


def test_retry_latest_turn_preserves_attachments(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        engine.get_or_activate(sid)
        engine.session_mgr.append_events(
            sid,
            [
                {
                    "role": "user",
                    "content": "look at this",
                    "attachments": [{"name": "abc.png", "path": "/tmp/abc-1a2b.png"}],
                },
                {"role": "assistant", "content": "ok"},
            ],
        )
        engine._start_turn = AsyncMock()
        engine._rewrite_session_transcript = lambda *_a, **_k: None

        await engine.retry_latest_turn(sid)

        engine._start_turn.assert_awaited_once()
        [message] = engine._start_turn.await_args.args[1]
        assert [a.path for a in message.attachments] == ["/tmp/abc-1a2b.png"]

    with _patch_sentinel():
        asyncio.run(_run())


def test_finalize_failed_turn_dispatches_unattended_failure_notification(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        engine._notification_router = AsyncMock()
        engine._notification_router.dispatch_turn_outcome = AsyncMock(
            return_value=type("Delivery", (), {"delivered_subscription_ids": {"sub-1"}})()
        )
        sid = engine.session_mgr.create_session("user", user="thies", unattended=True).session_id
        active = engine.get_or_activate(sid)
        engine.session_mgr.append_events(sid, [{"role": "user", "content": "run"}])

        await engine._finalize_failed_turn(
            active,
            sid,
            ["run"],
            turn_id="t1",
            turn_event_start=0,
            terminal_message="The previous turn failed before completion.",
        )

        engine._notification_router.dispatch_turn_outcome.assert_awaited_once_with(
            session_id=sid,
            assistant_event_index=1,
            event_index=1,
            kind="unattended_turn_failed",
            title="Automation Failed",
            body="The previous turn failed before completion.",
        )
        assert active.pending_notifications == {f"done:{sid}:1:unattended_turn_failed": {"sub-1"}}

    with _patch_sentinel():
        asyncio.run(_run())

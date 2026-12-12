"""A server that dies during a turn runs no finalization: the next start ends the turn."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo

from carapace.models.compaction import CompactionNode, SessionCompaction
from carapace.session import SessionEngine
from carapace.session.compaction import make_fold_message
from carapace.session.manager import SessionManager
from carapace.session.transcript import completed_event_turns, completed_model_turn_end_indexes
from carapace.session.turns import SERVER_RESTARTED_MESSAGE
from carapace.ws_models import Attachment, TurnMessage
from tests.session_helpers import _make_engine, _patch_sentinel, _until

from .streaming_model import ReplayStreamModel

_FIRST_TURN: list[dict[str, Any]] = [
    {"role": "user", "content": "hi", "turn_id": "t1"},
    {"role": "assistant", "content": "hello", "turn_id": "t1"},
]
_CUT_OFF_TURN: list[dict[str, Any]] = [
    {"role": "user", "content": "fix it", "turn_id": "t2"},
    {"role": "assistant", "content": "I look first.", "partial": True},
    {"role": "tool_call", "tool": "read", "args": {"path": "a"}, "tool_id": "u1", "model_tool_call_id": "c1"},
    {"role": "tool_result", "tool": "read", "result": "A", "tool_id": "u1", "model_tool_call_id": "c1"},
    # Two calls in parallel: one finished, the other ran when the server died.
    {"role": "tool_call", "tool": "read", "args": {"path": "b"}, "tool_id": "u2", "model_tool_call_id": "c2"},
    {"role": "tool_call", "tool": "exec", "args": {"command": "make"}, "tool_id": "u3", "model_tool_call_id": "c3"},
    {"role": "tool_result", "tool": "read", "result": "B", "tool_id": "u2", "model_tool_call_id": "c2"},
]


def _first_turn_history() -> list[ModelMessage]:
    return [
        ModelRequest(parts=[UserPromptPart("hi", timestamp=datetime.now(tz=UTC) - timedelta(days=100))]),
        ModelResponse(parts=[ThinkingPart("hm"), TextPart("hello")]),
    ]


def _session(engine: SessionEngine, events: list[dict[str, Any]], *, running: str | None = "t2") -> str:
    """A session whose process died after *events*, during the turn *running*."""
    mgr = engine.session_mgr
    state = mgr.create_session("user", user="thies")
    state.running_turn_id = running
    mgr.save_state(state)
    sid = state.session_id
    last = datetime.now(tz=UTC) - timedelta(minutes=5)
    mgr.append_events(
        sid,
        [
            {"timestamp": (last - timedelta(seconds=len(events) - 1 - index)).isoformat(), **event}
            for index, event in enumerate(events)
        ],
    )
    mgr.save_history(sid, _first_turn_history())
    return sid


@pytest.fixture
def engine(tmp_path: Path, db_factory) -> SessionEngine:
    with _patch_sentinel():
        return _make_engine(tmp_path, session_factory=db_factory)


def _prompts(history: list[ModelMessage]) -> list[object]:
    return [part.content for message in history for part in message.parts if isinstance(part, UserPromptPart)]


def _returns(history: list[ModelMessage]) -> dict[str, object]:
    return {
        part.tool_call_id: part.content
        for message in history
        for part in message.parts
        if isinstance(part, ToolReturnPart)
    }


def test_a_cut_off_turn_ends_in_the_transcript_the_history_and_the_status(engine: SessionEngine) -> None:
    mgr = engine.session_mgr
    sid = _session(engine, [*_FIRST_TURN, *_CUT_OFF_TURN])
    before = mgr.load_history(sid)

    engine.close_cut_off_turns()

    events = mgr.load_events(sid)
    assert len(events) == len(_FIRST_TURN) + len(_CUT_OFF_TURN) + 2
    result, error = events[-2:]
    assert (result["role"], result["tool_id"], result["model_tool_call_id"]) == ("tool_result", "u3", "c3")
    assert "The server restarted while this call was running" in result["result"]
    assert (error["role"], error["content"], error["turn_id"]) == ("error", SERVER_RESTARTED_MESSAGE, "t2")

    history = mgr.load_history(sid)
    # Byte-identical, thinking included: what the provider has cached of it stays valid.
    assert history[: len(before)] == before
    assert _prompts(history) == ["hi", "fix it"]
    returns = _returns(history)
    assert (returns["c1"], returns["c2"]) == ("A", "B")
    assert "check before you repeat it" in str(returns["c3"])
    calls = [part.tool_call_id for m in history for part in m.parts if isinstance(part, ToolCallPart)]
    assert calls == ["c1", "c2", "c3"]
    assert isinstance(history[-1], ModelResponse) and history[-1].parts == [TextPart(SERVER_RESTARTED_MESSAGE)]
    # Both stores count the turn, which reset, fork and compaction rely on.
    assert len(completed_model_turn_end_indexes(history)) == len(completed_event_turns(events)) == 2

    assert mgr.unread_sessions([sid]) == mgr.failed_sessions([sid]) == {sid}
    assert mgr.load_state(sid).running_turn_id is None


def test_a_second_start_changes_nothing(engine: SessionEngine) -> None:
    sid = _session(engine, [*_FIRST_TURN, *_CUT_OFF_TURN])
    engine.close_cut_off_turns()
    events, history = engine.session_mgr.load_events(sid), engine.session_mgr.load_history(sid)

    assert engine.session_mgr.session_ids_with_cut_off_turn() == []
    engine.close_cut_off_turns()

    assert engine.session_mgr.load_events(sid) == events
    assert engine.session_mgr.load_history(sid) == history


def test_only_sessions_whose_state_names_a_running_turn_are_found(engine: SessionEngine) -> None:
    running = _session(engine, [*_FIRST_TURN, *_CUT_OFF_TURN])
    # An open turn alone is no evidence: a reset or a fork may have cut inside it on purpose.
    _session(engine, [*_FIRST_TURN, *_CUT_OFF_TURN], running=None)
    _session(engine, _FIRST_TURN, running=None)

    assert engine.session_mgr.session_ids_with_cut_off_turn() == [running]


def test_fork_and_reset_inside_a_turn_are_not_cut_off(engine: SessionEngine) -> None:
    events = [
        *_FIRST_TURN,
        {"role": "user", "content": "more", "turn_id": "t2"},
        {"role": "assistant", "content": "thinking", "partial": True, "turn_id": "t2"},
        {"role": "assistant", "content": "sure", "turn_id": "t2"},
    ]
    sid, other = _session(engine, events, running=None), _session(engine, events, running=None)
    with _patch_sentinel():
        at_prompt = engine.fork_session(sid, event_index=2).session_id
        at_partial = engine.fork_session(sid, event_index=3).session_id
        asyncio.run(engine.reset_to_turn(other, 2))
    engine._active.clear()

    assert engine.session_mgr.session_ids_with_cut_off_turn() == []
    for session_id in (at_prompt, at_partial, other):
        assert engine.session_mgr.load_events(session_id)[-1].get("content") != SERVER_RESTARTED_MESSAGE


def test_a_marker_whose_turn_ended_or_never_began_is_only_cleared(engine: SessionEngine) -> None:
    ended = _session(engine, [*_FIRST_TURN, *_CUT_OFF_TURN, {"role": "error", "content": "boom", "turn_id": "t2"}])
    never_began = _session(engine, _FIRST_TURN, running="t3")
    events = {sid: engine.session_mgr.load_events(sid) for sid in (ended, never_began)}

    engine.close_cut_off_turns()

    for sid in (ended, never_began):
        assert engine.session_mgr.load_events(sid) == events[sid]
        assert engine.session_mgr.load_state(sid).running_turn_id is None
    assert engine.session_mgr.unread_sessions([ended, never_began]) == set()


def test_messages_handed_to_the_turn_and_attachments_reach_the_history(engine: SessionEngine) -> None:
    attachment = Attachment(name="plan.pdf", path="/tmp/plan.pdf", size=3)
    first = {**_CUT_OFF_TURN[0], "attachments": [attachment.model_dump()]}
    handed_over = {"role": "user", "content": "and be quick", "turn_id": "t2"}
    sid = _session(engine, [*_FIRST_TURN, first, *_CUT_OFF_TURN[1:4], handed_over])

    engine.close_cut_off_turns()

    history = engine.session_mgr.load_history(sid)
    _hi, fix_it, be_quick = _prompts(history)
    assert "/tmp/plan.pdf" in str(fix_it) and str(fix_it).endswith("fix it")
    assert be_quick == "and be quick"
    # In the request with the tool result it followed, so it starts no turn of its own.
    assert len(completed_model_turn_end_indexes(history)) == 2


def test_a_fold_during_the_turn_is_kept(engine: SessionEngine) -> None:
    mgr = engine.session_mgr
    folded = {"compaction": {"folded_into": "n1"}}
    sid = _session(
        engine,
        [*({**event, **folded} for event in [*_FIRST_TURN, *_CUT_OFF_TURN[:4]]), *_CUT_OFF_TURN[4:]],
    )
    node = CompactionNode(id="n1", summary="SUMMARY", orig_tokens=9, summary_tokens=1, created_at=datetime.now(UTC))
    mgr.save_compaction(sid, SessionCompaction(nodes=[node]))

    engine.close_cut_off_turns()

    history = mgr.load_history(sid)
    assert _prompts(history) == [make_fold_message("SUMMARY").parts[0].content]
    assert list(_returns(history)) == ["c2", "c3"]
    assert mgr.load_compaction(sid).nodes == [node]


def test_a_fold_of_earlier_turns_during_the_turn_is_kept(engine: SessionEngine) -> None:
    mgr = engine.session_mgr
    folded = {"compaction": {"folded_into": "n1"}}
    sid = _session(engine, [*({**event, **folded} for event in _FIRST_TURN), *_CUT_OFF_TURN])
    node = CompactionNode(id="n1", summary="SUMMARY", orig_tokens=9, summary_tokens=1, created_at=datetime.now(UTC))
    mgr.save_compaction(sid, SessionCompaction(nodes=[node]))

    engine.close_cut_off_turns()

    assert _prompts(mgr.load_history(sid)) == [make_fold_message("SUMMARY").parts[0].content, "fix it"]


def test_a_fold_from_before_the_turn_stays_where_it_is(engine: SessionEngine) -> None:
    mgr = engine.session_mgr
    folded = {"compaction": {"folded_into": "n1"}}
    middle = [
        {"role": "user", "content": "more", "turn_id": "t1b"},
        {"role": "assistant", "content": "sure", "turn_id": "t1b"},
    ]
    sid = _session(engine, [*({**event, **folded} for event in _FIRST_TURN), *middle, *_CUT_OFF_TURN])
    node = CompactionNode(id="n1", summary="SUMMARY", orig_tokens=9, summary_tokens=1, created_at=datetime.now(UTC))
    mgr.save_compaction(sid, SessionCompaction(nodes=[node]))
    old = datetime.now(tz=UTC) - timedelta(days=100)
    mgr.save_history(
        sid,
        [
            make_fold_message("SUMMARY"),
            ModelRequest(parts=[UserPromptPart("more", timestamp=old)]),
            ModelResponse(parts=[ThinkingPart("hm"), TextPart("sure")]),
        ],
    )
    before = mgr.load_history(sid)

    engine.close_cut_off_turns()

    history = mgr.load_history(sid)
    assert history[:3] == before
    assert _prompts(history)[1:] == ["more", "fix it"]


def test_the_marker_of_a_lost_provider_compaction_goes_and_a_failure_stays(engine: SessionEngine) -> None:
    done = {"role": "compaction", "provider": "anthropic", "summary": "s"}
    failed = {"role": "compaction", "provider": "anthropic", "failed": "skipped"}
    sid = _session(engine, [*_FIRST_TURN, done, *_CUT_OFF_TURN[:4], done, failed])

    engine.close_cut_off_turns()

    markers = [event for event in engine.session_mgr.load_events(sid) if event["role"] == "compaction"]
    assert [bool(marker.get("failed")) for marker in markers] == [False, True]


def test_a_turn_that_had_already_reached_the_history_is_not_added_again(engine: SessionEngine) -> None:
    sid = _session(engine, [*_FIRST_TURN, _CUT_OFF_TURN[0]])
    saved = [
        *engine.session_mgr.load_history(sid),
        ModelRequest(parts=[UserPromptPart("fix it")]),
        ModelResponse(parts=[TextPart("fixed")]),
    ]
    engine.session_mgr.save_history(sid, saved)

    engine.close_cut_off_turns()

    assert engine.session_mgr.load_history(sid) == saved
    assert engine.session_mgr.load_events(sid)[-1]["content"] == SERVER_RESTARTED_MESSAGE


def test_a_review_the_restart_cut_off_ends_without_a_verdict_of_the_sentinel(engine: SessionEngine) -> None:
    reviewing = {
        "role": "tool_call",
        "tool": "proxy_domain",
        "args": {"domain": "a.example"},
        "detail": "[sentinel] reviewing",
        "approval_source": "sentinel",
        "tool_id": "d1",
        "parent_tool_id": "u3",
    }
    decided = {**reviewing, "tool_id": "d0", "approval_verdict": "allow", "detail": "[sentinel] allowed"}
    sid = _session(engine, [*_FIRST_TURN, *_CUT_OFF_TURN, decided, reviewing])

    engine.close_cut_off_turns()

    rows = {event["tool_id"]: event for event in engine.session_mgr.load_events(sid) if event["role"] == "tool_call"}
    assert {key: rows["d0"][key] for key in decided} == decided
    settled = rows["d1"]
    assert (settled["approval_source"], settled["approval_verdict"]) == ("unknown", "deny")
    assert "server restarted" in settled["approval_explanation"]
    assert settled["parent_tool_id"] == "u3"


def test_an_open_request_is_closed_inside_the_turn(engine: SessionEngine) -> None:
    request = {"role": "domain_access_approval", "request_id": "r1", "domain": "a.example", "command": "make"}
    sid = _session(engine, [*_FIRST_TURN, *_CUT_OFF_TURN, request])

    engine.close_orphaned_approval_requests()
    engine.close_cut_off_turns()

    assert [event["role"] for event in engine.session_mgr.load_events(sid)[-4:]] == [
        "domain_access_approval",
        "domain_access_approval",
        "tool_result",
        "error",
    ]


def test_a_repair_that_dies_halfway_leaves_no_trace(engine: SessionEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = engine.session_mgr
    sid = _session(engine, [*_FIRST_TURN, *_CUT_OFF_TURN])
    events, history = mgr.load_events(sid), mgr.load_history(sid)

    def die(**_kwargs: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr("carapace.session.manager.SessionSpanRow", die)
        with pytest.raises(KeyboardInterrupt):
            engine.close_cut_off_turns()

    assert (mgr.load_events(sid), mgr.load_history(sid)) == (events, history)
    engine.close_cut_off_turns()
    assert _prompts(mgr.load_history(sid)) == ["hi", "fix it"]


def test_one_session_that_cannot_be_closed_does_not_stop_the_others(
    engine: SessionEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken, fine = (_session(engine, [*_FIRST_TURN, *_CUT_OFF_TURN]) for _ in range(2))
    load_history = SessionManager.load_history

    def load(self: SessionManager, session_id: str) -> list[ModelMessage]:
        if session_id == broken:
            raise ValueError("unreadable")
        return load_history(self, session_id)

    monkeypatch.setattr(SessionManager, "load_history", load)

    engine.close_cut_off_turns()

    assert engine.session_mgr.session_ids_with_cut_off_turn() == [broken]
    assert engine.session_mgr.load_events(fine)[-1]["role"] == "error"


def test_cut_off_turns_are_only_closed_before_any_session_is_active(engine: SessionEngine) -> None:
    sid = _session(engine, [*_FIRST_TURN, *_CUT_OFF_TURN])
    with _patch_sentinel():
        engine.get_or_activate(sid)

    with pytest.raises(RuntimeError, match="before any session is active"):
        engine.close_cut_off_turns()


def test_the_agent_continues_after_a_server_that_died_during_a_tool_call(tmp_path: Path, db_factory) -> None:
    requests: list[list[ModelMessage]] = []

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        requests.append(messages)
        match len(requests):
            case 1:
                return ModelResponse(parts=[ToolCallPart("read", {"path": "a"}, tool_call_id="c1")])
            case 2:
                return ModelResponse(parts=[ToolCallPart("read", {"path": "b"}, tool_call_id="c2")])
            case _:
                return ModelResponse(parts=[TextPart("continued")])

    def start() -> SessionEngine:
        started = _make_engine(tmp_path, session_factory=db_factory)
        started._model_factory = lambda _name, *, user: ReplayStreamModel(respond)
        return started

    async def read(_session_id: str, path: str, **_kwargs: object) -> str:
        if path == "b":
            await asyncio.Event().wait()
        return "content of a"

    async def _run() -> None:
        with _patch_sentinel():
            dying, restarted = start(), start()
            dying.sandbox_mgr.file_read = read  # type: ignore[method-assign]
            sid = dying.session_mgr.create_session("user", user="thies").session_id
            active = dying.get_or_activate(sid)
            await dying.send_message(sid, TurnMessage(content="read both"))
            await _until(lambda: "c2" in active.running_tool_calls)

            # The old process does nothing from here on, as if it had been killed.
            restarted.close_cut_off_turns()
            revived = restarted.get_or_activate(sid)
            await restarted.send_message(sid, TurnMessage(content="please continue"))
            await _until(lambda: revived.agent_task is None)

        assert active.agent_task is not None
        active.agent_task.cancel()
        sent = requests[2]
        assert _prompts(sent) == ["read both", "please continue"]
        assert _returns(sent)["c1"] == "content of a"
        assert "The server restarted" in str(_returns(sent)["c2"])

    asyncio.run(_run())


def _gated_engine(tmp_path: Path, db_factory) -> tuple[SessionEngine, asyncio.Event]:
    """An engine whose model answers each request only once the returned gate is set."""
    gate = asyncio.Event()

    async def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        await gate.wait()
        return ModelResponse(parts=[TextPart("done")])

    engine = _make_engine(tmp_path, session_factory=db_factory)
    engine._model_factory = lambda _name, *, user: ReplayStreamModel(respond)
    return engine, gate


def test_the_marker_names_the_running_turn_from_its_first_event_to_its_end(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        with _patch_sentinel():
            engine, gate = _gated_engine(tmp_path, db_factory)
            mgr = engine.session_mgr
            sid = mgr.create_session("user", user="thies").session_id
            active = engine.get_or_activate(sid)

            await engine.send_message(sid, TurnMessage(content="first"))
            running = mgr.load_state(sid).running_turn_id
            assert running is not None and mgr.load_events(sid)[0]["turn_id"] == running

            # Queued while it runs: the answer's end hands the marker to the turn the queue starts.
            await engine.send_message(sid, TurnMessage(content="second"))
            gate.set()
            await _until(lambda: len([e for e in mgr.load_events(sid) if e["role"] == "assistant"]) == 2)
            await _until(lambda: active.agent_task is None or active.agent_task.done())
            await asyncio.sleep(0)
            assert mgr.load_state(sid).running_turn_id is None
            second = next(e for e in mgr.load_events(sid) if e.get("content") == "second")
            assert second["turn_id"] != running

            # Stopped while it waits for the model.
            gate.clear()
            await engine.send_message(sid, TurnMessage(content="third"))
            assert mgr.load_state(sid).running_turn_id is not None
            await engine.submit_cancel(sid)
            assert mgr.load_state(sid).running_turn_id is None

            # Cancelled before its task ever ran.
            await engine.send_message(sid, TurnMessage(content="fourth"))
            assert active.agent_task is not None
            active.agent_task.cancel()
            await _until(lambda: mgr.load_state(sid).running_turn_id is None)
            assert mgr.load_events(sid)[-1]["role"] == "error"

    asyncio.run(_run())

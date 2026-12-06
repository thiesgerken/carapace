"""Turns with several user messages: stacked at the start, or handed over between tool calls."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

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
from pydantic_ai.models.function import AgentInfo, FunctionModel

from carapace.agent.loop import run_agent_turn
from carapace.models.session import TurnTrigger
from carapace.security.context import RewindEntry, UserMessageEntry
from carapace.session.compaction import split_merged_requests
from carapace.session.transcript import (
    completed_event_turns,
    completed_model_turn_end_indexes,
    rebuild_model_history_from_events,
    turn_start_indexes,
)
from carapace.session.turns import BACKGROUND_NOTE
from carapace.ws_models import Attachment, TurnMessage
from tests.session_helpers import _FakeSubscriber, _make_engine, _patch_sentinel, _without_timestamps
from tests.test_agent_loop import _make_deps
from tests.test_compaction_engine import _compact

_TRIGGER = TurnTrigger(
    automation_id="mail", automation_name="Mail router", kind="api", triggered_at=datetime(2026, 12, 6, tzinfo=UTC)
)
_MOVE = {"role": "visibility", "visibility": "background", "actor": "agent", "reason": None, "cause": None}


def _user(content: str, turn_id: str | None, **extra: Any) -> dict[str, Any]:
    return {"role": "user", "content": content, **({"turn_id": turn_id} if turn_id else {}), **extra}


def _call(tool_id: str) -> dict[str, Any]:
    return {"role": "tool_call", "tool": "exec", "args": {"command": "ls"}, "detail": "ls", "tool_id": tool_id}


def _result(tool_id: str) -> dict[str, Any]:
    return {"role": "tool_result", "tool": "exec", "result": "ok", "exit_code": 0, "tool_id": tool_id}


# A turn that starts with two messages and gets a third after its tool call, with foreground/background moves
# between the turns and inside one, then a turn of one message.
_EVENTS: list[dict[str, Any]] = [
    _user("a", "t1"),
    _user("b", "t1"),
    _MOVE,
    _call("c1"),
    _result("c1"),
    _user("c", "t1"),
    {"role": "assistant", "content": "answer 1", "turn_id": "t1"},
    _MOVE,
    _user("d", "t2"),
    {"role": "assistant", "content": "answer 2", "turn_id": "t2"},
]


def _history() -> list[ModelMessage]:
    return [
        ModelRequest(parts=[UserPromptPart(content="a"), UserPromptPart(content="b")]),
        ModelResponse(parts=[ToolCallPart(tool_name="exec", args={"command": "ls"}, tool_call_id="c1")]),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="exec", content="ok", tool_call_id="c1"), UserPromptPart(content="c")]
        ),
        ModelResponse(parts=[TextPart(content="answer 1")]),
        ModelRequest(parts=[UserPromptPart(content="d")]),
        ModelResponse(parts=[TextPart(content="answer 2")]),
    ]


def _prompts(message: ModelMessage) -> list[str]:
    return [p.content for p in message.parts if isinstance(p, UserPromptPart) and isinstance(p.content, str)]


def test_a_turns_messages_share_its_id_and_moves_change_no_boundary() -> None:
    assert turn_start_indexes(_EVENTS) == [0, 8]
    assert [(t.start_event_index, t.end_event_index) for t in completed_event_turns(_EVENTS)] == [(0, 6), (8, 9)]


def test_user_messages_without_ids_each_start_a_turn() -> None:
    events = [_user("a", None), {"role": "assistant", "content": "1"}, _user("b", None), _user("c", None)]

    assert turn_start_indexes(events) == [0, 2, 3]


def test_a_turn_a_restart_cut_off_stays_apart_from_the_next() -> None:
    events = [_user("lost", "t1"), _call("c1"), _user("next", "t2"), {"role": "assistant", "content": "ok"}]

    assert turn_start_indexes(events) == [0, 2]
    assert [(t.start_event_index, t.end_event_index) for t in completed_event_turns(events)] == [(2, 3)]


def test_model_history_starts_a_turn_only_at_a_request_without_tool_returns() -> None:
    assert completed_model_turn_end_indexes(_history()) == [3, 5]


def test_rebuilt_history_regroups_a_turns_messages() -> None:
    rebuilt = rebuild_model_history_from_events(_EVENTS)

    assert [_prompts(m) for m in rebuilt if isinstance(m, ModelRequest)] == [["a", "b"], ["c"], ["d"]]
    assert completed_model_turn_end_indexes(rebuilt) == [3, 5]


def test_loading_history_keeps_a_turns_messages_and_splits_merged_turns() -> None:
    task_done = ToolReturnPart(tool_name="task_done", content="done", tool_call_id="t")
    merged = ModelRequest(parts=[task_done, UserPromptPart(content="x"), UserPromptPart(content="y")])

    history = _history()
    assert split_merged_requests(history) == history
    assert [m.parts for m in split_merged_requests([merged])] == [
        [task_done],
        [UserPromptPart(content="x", timestamp=merged.parts[1].timestamp), merged.parts[2]],
    ]


def _engine_with(tmp_path: Path, db_factory, events: list[dict[str, Any]], history: list[ModelMessage]):
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = engine.session_mgr.create_session("user", user="thies").session_id
    active = engine.get_or_activate(sid)
    engine.session_mgr.save_events(sid, events)
    engine.session_mgr.save_history(sid, history)
    return engine, sid, active


@pytest.mark.anyio
async def test_retry_sends_all_of_a_turns_messages_again(tmp_path: Path, db_factory) -> None:
    attachment = Attachment(name="a.png", path="/tmp/a-1.png")
    events = [
        _user("a", "t1", attachments=[attachment.model_dump()]),
        _user("b", "t1", trigger=_TRIGGER.model_dump(mode="json")),
        *_EVENTS[2:7],
    ]
    engine, sid, _active = _engine_with(tmp_path, db_factory, events, _history()[:4])
    engine._start_turn = AsyncMock(return_value="t9")

    assert await engine.retry_latest_turn(sid) == "t9"

    assert engine._start_turn.await_args.args[1] == [
        TurnMessage(content="a", attachments=[attachment]),
        TurnMessage(content="b", trigger=_TRIGGER),
        TurnMessage(content="c"),
    ]
    assert engine.session_mgr.load_events(sid) == []


@pytest.mark.anyio
async def test_retry_after_a_cut_off_turn_sends_only_the_last_turn(tmp_path: Path, db_factory) -> None:
    events = [_user("lost", "t1"), _call("c1"), _user("next", "t2"), {"role": "assistant", "content": "ok"}]
    history = [ModelRequest(parts=[UserPromptPart(content="next")]), ModelResponse(parts=[TextPart(content="ok")])]
    engine, sid, _active = _engine_with(tmp_path, db_factory, events, history)
    engine._start_turn = AsyncMock(return_value="t9")

    await engine.retry_latest_turn(sid)

    assert engine._start_turn.await_args.args[1] == [TurnMessage(content="next")]
    assert [e["content"] for e in engine.session_mgr.load_events(sid) if e["role"] == "user"] == ["lost"]


@pytest.mark.parametrize(
    ("cut", "last_request"),
    [
        (1, ["a", "b"]),  # inside the stacked start
        (5, ["c"]),  # at the message handed over after the tool return
    ],
)
def test_fork_inside_a_turn_with_several_messages(
    tmp_path: Path, db_factory, cut: int, last_request: list[str]
) -> None:
    engine, sid, _active = _engine_with(tmp_path, db_factory, _EVENTS, _history())

    forked = engine.fork_session(sid, event_index=cut)

    assert _without_timestamps(engine.session_mgr.load_events(forked.session_id)) == _EVENTS[: cut + 1]
    history = engine.session_mgr.load_history(forked.session_id)
    assert _prompts(history[-1]) == last_request
    assert completed_model_turn_end_indexes(history) == []


def test_fork_at_a_turns_end_keeps_its_history_whole(tmp_path: Path, db_factory) -> None:
    engine, sid, _active = _engine_with(tmp_path, db_factory, _EVENTS, _history())

    forked = engine.fork_session(sid, event_index=6)

    history = engine.session_mgr.load_history(forked.session_id)
    assert [_prompts(m) for m in history] == [["a", "b"], [], ["c"], []]
    assert completed_model_turn_end_indexes(history) == [3]


@pytest.mark.anyio
async def test_rewind_counts_removed_turns_not_messages(tmp_path: Path, db_factory) -> None:
    events = [_user("x", "t0"), {"role": "assistant", "content": "0", "turn_id": "t0"}, *_EVENTS]
    history = [ModelRequest(parts=[UserPromptPart(content="x")]), ModelResponse(parts=[TextPart(content="0")])]
    engine, sid, active = _engine_with(tmp_path, db_factory, events, history + _history())

    await engine.reset_to_turn(sid, 1)

    assert active.security is not None
    assert active.security.action_log[-1] == RewindEntry(user_message="x", removed_turns=2)


@pytest.mark.anyio
async def test_a_turn_starts_with_each_of_its_messages(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    sid = engine.session_mgr.create_session("automation", user="thies", visibility="background").session_id
    active = engine.get_or_activate(sid)
    subscriber = _FakeSubscriber()
    engine.subscribe(sid, subscriber)
    turns: list[list[str]] = []

    async def _turn(prompts: list[str], *_a: Any, **_kw: Any) -> tuple[list[Any], str, str, None]:
        turns.append(prompts)
        return [], "ok", "", None

    attachment = Attachment(name="a.png", path="/tmp/a-1.png")
    with patch("carapace.session.engine.run_agent_turn", new=_turn):
        turn_id = await engine._start_turn(
            active,
            [TurnMessage(content="first", attachments=[attachment]), TurnMessage(content="second", trigger=_TRIGGER)],
        )
        assert active.agent_task is not None
        await active.agent_task

    # One prompt per message, the background note once, at the end of the last one.
    [[first, second]] = turns
    assert first.endswith("first") and attachment.path in first
    assert second == f"second{BACKGROUND_NOTE}"
    user_events = [e for e in engine.session_mgr.load_events(sid) if e["role"] == "user"]
    assert [(e["content"], e["turn_id"]) for e in user_events] == [("first", turn_id), ("second", turn_id)]
    assert subscriber.user_messages == ["first", "second"]
    assert subscriber.user_message_triggers == [None, _TRIGGER]


@pytest.mark.anyio
async def test_a_stacked_start_is_one_request_after_the_history_it_continues(tmp_path: Path) -> None:
    deps = _make_deps(tmp_path, unattended=False)
    sent: list[list[ModelMessage]] = []

    async def _stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        sent.append(messages)
        yield "both answered"

    deps.agent_model = FunctionModel(stream_function=_stream)
    # An unattended turn's history ends in its output tool's return, which a request appended after it would join.
    history: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="earlier")]),
        ModelResponse(parts=[ToolCallPart(tool_name="task_done", args={"result": "r"}, tool_call_id="d")]),
        ModelRequest(parts=[ToolReturnPart(tool_name="task_done", content="done", tool_call_id="d")]),
    ]

    messages, output, _thinking, _status = await run_agent_turn(
        ["one", "two", "three"], deps, list(history), AsyncMock(), AsyncMock()
    )

    assert output == "both answered"
    assert messages[:3] == history
    assert [type(p) for p in messages[3].parts] == [UserPromptPart] * 3
    assert _prompts(messages[3]) == ["one", "two", "three"]
    assert _prompts(sent[0][-1]) == ["one", "two", "three"]
    assert [e.content for e in deps.security.action_log if isinstance(e, UserMessageEntry)] == ["one", "two", "three"]


def test_compaction_maps_folded_turns_with_several_messages_to_their_events(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        events: list[dict[str, Any]] = []
        history: list[ModelMessage] = []
        for i in range(3):
            events += [_user(f"q{i}a", f"t{i}"), _user(f"q{i}b", f"t{i}")]
            events.append({"role": "assistant", "content": f"answer {i}", "turn_id": f"t{i}"})
            history.append(ModelRequest(parts=[UserPromptPart(content=f"q{i}a"), UserPromptPart(content=f"q{i}b")]))
            history.append(ModelResponse(parts=[TextPart(content=f"answer {i}")]))
        engine, sid, active = _engine_with(tmp_path, db_factory, events, history)

        report = await _compact(engine, active, keep_turns=1)

        assert report.turns_folded == 2
        folded = [bool(e.get("compaction", {}).get("folded_into")) for e in engine.session_mgr.load_events(sid)]
        assert folded == [True] * 6 + [False] * 3

    asyncio.run(_run())


@pytest.mark.parametrize(("cut", "last_request"), [(1, ["a", "b"]), (5, ["c"])])
@pytest.mark.anyio
async def test_rewind_inside_a_turn_with_several_messages(
    tmp_path: Path, db_factory, cut: int, last_request: list[str]
) -> None:
    engine, sid, active = _engine_with(tmp_path, db_factory, _EVENTS, _history())

    await engine.reset_to_turn(sid, cut)

    assert _without_timestamps(engine.session_mgr.load_events(sid)) == _EVENTS[: cut + 1]
    history = engine.session_mgr.load_history(sid)
    assert _prompts(history[-1]) == last_request
    assert completed_model_turn_end_indexes(history) == []
    assert active.security is not None
    assert active.security.action_log[-1] == RewindEntry(user_message=last_request[-1], removed_turns=1)


@pytest.mark.anyio
async def test_the_first_hook_of_a_stacked_start_sees_every_message(tmp_path: Path) -> None:
    """In-run compaction runs before the first request: it sees, and a failure of it keeps, all the messages."""
    deps = _make_deps(tmp_path, unattended=False)
    seen: list[list[str]] = []

    async def _failing_compaction(messages: list[ModelMessage]) -> list[ModelMessage] | None:
        seen.append(_prompts(messages[-1]))
        raise RuntimeError("compaction failed")

    deps.compact_history = _failing_compaction
    snapshots: list[list[Any]] = []

    with pytest.raises(RuntimeError, match="compaction failed"):
        await run_agent_turn(["one", "two"], deps, [], AsyncMock(), AsyncMock(), on_messages_snapshot=snapshots.append)

    assert seen == [["one", "two"]]
    assert _prompts(snapshots[-1][-1]) == ["one", "two"]


def _turn_with_a_handed_over_message(i: int) -> tuple[list[dict[str, Any]], list[ModelMessage]]:
    call = f"c{i}"
    events = [_user(f"a{i}", f"t{i}"), _user(f"b{i}", f"t{i}"), _call(call), _result(call), _user(f"c{i}", f"t{i}")]
    events.append({"role": "assistant", "content": f"answer {i}", "turn_id": f"t{i}"})
    history = [
        ModelRequest(parts=[UserPromptPart(content=f"a{i}"), UserPromptPart(content=f"b{i}")]),
        ModelResponse(parts=[ToolCallPart(tool_name="exec", args={"command": "ls"}, tool_call_id=call)]),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="exec", content="ok", tool_call_id=call), UserPromptPart(content=f"c{i}")]
        ),
        ModelResponse(parts=[TextPart(content=f"answer {i}")]),
    ]
    return events, history


def test_compaction_folds_a_message_handed_over_with_its_turn(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        turns = [_turn_with_a_handed_over_message(i) for i in range(3)]
        events = [e for turn_events, _ in turns for e in turn_events]
        history = [m for _, turn_history in turns for m in turn_history]
        engine, sid, active = _engine_with(tmp_path, db_factory, events, history)

        report = await _compact(engine, active, keep_turns=1)

        assert report.turns_folded == 2
        folded = [bool(e.get("compaction", {}).get("folded_into")) for e in engine.session_mgr.load_events(sid)]
        assert folded == [True] * 12 + [False] * 6

    asyncio.run(_run())


def test_rebuilding_a_hand_over_after_a_reply_without_output_keeps_one_turn() -> None:
    """The events don't record pydantic-ai's feedback on a reply without an output tool call; the rebuild adds it."""
    events = [
        _user("sort my mail", "t1"),
        {"role": "assistant", "content": "Sorting the mail now.", "partial": True},
        _user("also the spam folder", "t1"),
        {"role": "assistant", "content": "sorted", "turn_id": "t1"},
    ]

    rebuilt = rebuild_model_history_from_events(events)

    handed_over = rebuilt[2]
    assert isinstance(handed_over, ModelRequest)
    assert [type(p) for p in handed_over.parts] == [RetryFeedbackPart, UserPromptPart]
    assert len(completed_model_turn_end_indexes(rebuilt)) == len(completed_event_turns(events)) == 1

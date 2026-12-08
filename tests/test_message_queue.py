"""The session's message queue: what is sent while a turn runs waits on the server for the next turn."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from carapace.models.session import SessionAutomationRunContext, TurnTrigger
from carapace.session import SessionEngine
from carapace.session.errors import SessionConflictError
from carapace.session.manager import SessionManager
from carapace.session.types import ActiveSession
from carapace.ws_models import Attachment, FinalStatus, MessageQueued, MessageStarted, TurnMessage
from tests.session_helpers import _drain_background_tasks, _FakeSubscriber, _make_engine, _patch_sentinel
from tests.test_autonomy_limit import _finish_turn


class _Turns:
    """Stands in for the agent: records each turn's prompts; a turn runs until released, then answers or fails."""

    def __init__(self) -> None:
        self.prompts: list[list[str]] = []
        self.release = asyncio.Event()
        self.fail = False
        self.final_status: FinalStatus | None = None

    async def run(
        self, prompts: list[str], *_args: Any, **_kwargs: Any
    ) -> tuple[list[Any], str, str, FinalStatus | None]:
        self.prompts.append(prompts)
        await self.release.wait()
        self.release.clear()
        if self.fail:
            raise RuntimeError("provider down")
        return [], "ok", "", self.final_status


@asynccontextmanager
async def _session(tmp_path: Path, db_factory) -> AsyncIterator[tuple[SessionEngine, ActiveSession, _Turns]]:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    active = engine.get_or_activate(engine.session_mgr.create_session("user", user="thies").session_id)
    turns = _Turns()
    with patch("carapace.session.engine.run_agent_turn", new=turns.run):
        yield engine, active, turns
        # Let every turn still waiting (and any its end starts) finish before the engine goes.
        while active.agent_task is not None and not active.agent_task.done():
            turns.release.set()
            await asyncio.sleep(0.01)
        await _drain_background_tasks(active)


async def _until(condition: Any) -> None:
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


def _text(content: str) -> TurnMessage:
    return TurnMessage(content=content)


def _queued(engine: SessionEngine, active: ActiveSession) -> list[str]:
    return [m.content for m in engine.session_mgr.load_queue(active.state.session_id)]


@pytest.mark.anyio
async def test_messages_sent_while_a_turn_runs_start_the_next_turn_together(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        subscribers = [_FakeSubscriber(), _FakeSubscriber()]
        for subscriber in subscribers:
            engine.subscribe(sid, subscriber)

        started = await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        queued = [await engine.send_message(sid, _text(c)) for c in ("second", "third")]

        assert isinstance(started, MessageStarted)
        assert all(isinstance(q, MessageQueued) for q in queued)
        assert _queued(engine, active) == ["second", "third"]

        turns.release.set()
        await _until(lambda: len(turns.prompts) == 2)

        assert turns.prompts == [["first"], ["second", "third"]]
        assert _queued(engine, active) == []
        await _until(lambda: subscribers[1].queue_updates[-1:] == [[]])
        # Every client sees the same queue, change by change.
        assert subscribers[0].queue_updates == subscribers[1].queue_updates == [["second"], ["second", "third"], []]


@pytest.mark.anyio
async def test_a_stopped_turn_hands_over_to_the_queue(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        await engine.send_message(sid, _text("second"))

        await engine.submit_cancel(sid)

        await _until(lambda: len(turns.prompts) == 2)
        assert turns.prompts[1] == ["second"]
        assert engine.is_agent_running(sid)


@pytest.mark.anyio
async def test_interrupt_queues_the_message_and_stops_the_turn(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        await engine.send_message(sid, _text("second"))

        answer = await engine.send_message(sid, _text("stop, do this"), interrupt=True)

        assert isinstance(answer, MessageQueued)
        await _until(lambda: len(turns.prompts) == 2)
        assert turns.prompts[1] == ["second", "stop, do this"]
        assert engine.session_mgr.load_events(sid)[1]["role"] == "error"


@pytest.mark.anyio
async def test_a_failed_turn_leaves_the_queue_until_the_next_send(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        await engine.send_message(sid, _text("second"))
        turns.fail = True

        turns.release.set()
        await _finish_turn(active)

        assert len(turns.prompts) == 1
        assert _queued(engine, active) == ["second"]

        turns.fail = False
        answer = await engine.send_message(sid, _text("third"))

        assert isinstance(answer, MessageStarted)
        await _until(lambda: len(turns.prompts) == 2)
        assert turns.prompts[1] == ["second", "third"]


@pytest.mark.anyio
async def test_a_message_sent_during_a_compaction_starts_a_turn_after_it(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        with engine._rewriting_history(active):
            answer = await engine.send_message(sid, _text("hi"), interrupt=True)
            assert isinstance(answer, MessageQueued)
            assert not turns.prompts

        await _until(lambda: turns.prompts)
        assert turns.prompts == [["hi"]]


@pytest.mark.anyio
async def test_recall_takes_a_message_back_unless_a_turn_took_it_first(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        attachment = Attachment(name="a.png", path="/tmp/a-1.png")
        kept = await engine.send_message(sid, TurnMessage(content="keep", attachments=[attachment]))
        late = await engine.send_message(sid, _text("too late"))
        assert isinstance(kept, MessageQueued) and isinstance(late, MessageQueued)

        recalled = engine.recall_queued_message(sid, kept.queued_message_id)

        assert (recalled.content, recalled.attachments) == ("keep", [attachment])
        turns.release.set()
        await _until(lambda: len(turns.prompts) == 2)
        assert turns.prompts[1] == ["too late"]
        with pytest.raises(SessionConflictError, match="no longer queued"):
            engine.recall_queued_message(sid, late.queued_message_id)


@pytest.mark.anyio
async def test_retry_takes_the_queue_along_and_a_fork_leaves_it(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        await engine.send_message(sid, _text("second"))
        turns.fail = True
        turns.release.set()
        await _finish_turn(active)
        turns.fail = False

        forked = engine.fork_session(sid, event_index=len(engine.session_mgr.load_events(sid)) - 1)
        await engine.retry_latest_turn(sid)

        await _until(lambda: len(turns.prompts) == 2)
        assert turns.prompts[1] == ["first", "second"]
        assert engine.session_mgr.load_queue(forked.session_id) == []


@pytest.mark.anyio
async def test_an_archived_session_keeps_its_queue_and_refuses_changes(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, _turns):
        sid = active.state.session_id
        queued = engine.session_mgr.enqueue(sid, _text("waiting"))
        active.state.attributes.archived = True

        with pytest.raises(SessionConflictError, match="Archived"):
            await engine.send_message(sid, _text("hi"))
        with pytest.raises(SessionConflictError, match="Archived"):
            engine.recall_queued_message(sid, queued.id)
        assert _queued(engine, active) == ["waiting"]
        active.state.attributes.archived = False


def test_the_queue_survives_a_restart(tmp_path: Path, db_factory) -> None:
    sessions = SessionManager(db_factory, tmp_path)
    sid = sessions.create_session("user", user="thies").session_id
    sessions.enqueue(sid, _text("one"))
    sessions.enqueue(sid, _text("two"))

    assert [m.content for m in SessionManager(db_factory, tmp_path).load_queue(sid)] == ["one", "two"]


@pytest.mark.parametrize("end", ["cancel", "deactivate"])
@pytest.mark.anyio
async def test_a_turn_cancelled_by_anything_but_stop_leaves_the_queue(tmp_path: Path, db_factory, end: str) -> None:
    """A shutdown cancels every task, and deleting a session deactivates it: neither may take the queue."""
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        await engine.send_message(sid, _text("waits"))
        task = active.agent_task
        assert task is not None

        if end == "cancel":
            task.cancel()
        else:
            engine.deactivate(sid)
        await asyncio.wait([task])
        await asyncio.sleep(0.05)

        assert turns.prompts == [["first"]]
        assert _queued(engine, active) == ["waits"]


# --- Automation runs ---


def _run(content: str, *, data: str | None = None) -> TurnMessage:
    fired = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
    return TurnMessage(
        content=content,
        trigger=TurnTrigger(automation_id="mail", automation_name="Mail router", kind="api", triggered_at=fired),
        run_context=SessionAutomationRunContext(
            automation_id="mail", trigger_kind="api", triggered_at=fired, data=data
        ),
    )


@pytest.mark.anyio
async def test_runs_at_a_busy_session_wait_and_are_answered_together(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)

        answers = [await engine.submit_run(sid, _run(f"mail {n}", data=f"mail-{n}")) for n in (1, 2)]

        assert all(isinstance(a, MessageQueued) for a in answers)
        assert active.state.latest_automation_run is None
        # Clients see the trigger; the run context stays with the row.
        assert all("run_context" not in m.model_dump() for m in engine.session_mgr.load_queue(sid))
        turns.release.set()
        await _until(lambda: len(turns.prompts) == 2)
        assert turns.prompts[1] == ["mail 1", "mail 2"]
        user_events = [e for e in engine.session_mgr.load_events(sid) if e["role"] == "user"]
        assert [e.get("trigger", {}).get("automation_name") for e in user_events] == [
            None,
            "Mail router",
            "Mail router",
        ]
        # The last run of the turn is the session's latest run.
        assert active.state.latest_automation_run is not None and active.state.latest_automation_run.data == "mail-2"
        saved = engine.session_mgr.load_state(sid)
        assert saved is not None and saved.latest_automation_run == active.state.latest_automation_run


@pytest.mark.anyio
async def test_a_run_at_an_idle_session_with_an_empty_queue_starts_its_turn(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id

        answer = await engine.submit_run(sid, _run("mail 1", data="mail-1"))

        assert isinstance(answer, MessageStarted)
        await _until(lambda: turns.prompts == [["mail 1"]])
        assert active.state.latest_automation_run is not None and active.state.latest_automation_run.data == "mail-1"
        saved = engine.session_mgr.load_state(sid)
        assert saved is not None and saved.latest_automation_run == active.state.latest_automation_run


@pytest.mark.anyio
async def test_a_run_never_restarts_a_queue_a_failed_turn_stalled(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        turns.fail = True
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        await engine.send_message(sid, _text("second"))
        turns.release.set()
        await _finish_turn(active)
        turns.fail = False

        answer = await engine.submit_run(sid, _run("mail 1"))

        assert isinstance(answer, MessageQueued)
        assert not engine.is_agent_running(sid)
        assert _queued(engine, active) == ["second", "mail 1"]
        assert len(turns.prompts) == 1


@pytest.mark.anyio
async def test_a_turn_the_agent_reports_failed_still_hands_over_to_the_queue(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        await engine.send_message(sid, _text("second"))
        await engine.submit_run(sid, _run("mail 1"))
        turns.final_status = "warning"

        turns.release.set()
        await _until(lambda: len(turns.prompts) == 2)

        assert turns.prompts[1] == ["second", "mail 1"]
        assert _queued(engine, active) == []
        assert engine.session_mgr.failed_sessions([sid]) == {sid}


@pytest.mark.anyio
async def test_a_turn_with_a_message_of_the_user_among_runs_is_theirs(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        router = AsyncMock()
        router.dispatch_turn_outcome = AsyncMock(return_value=SimpleNamespace(delivered_subscription_ids=set()))
        engine._notification_router = router
        await engine.submit_run(sid, _run("mail 1", data="mail-1"))
        await _until(lambda: turns.prompts)
        await engine.submit_run(sid, _run("mail 2", data="mail-2"))
        await engine.send_message(sid, _text("and file it"))

        turns.release.set()
        await _until(lambda: len(turns.prompts) == 2)
        turns.release.set()
        await _until(lambda: router.dispatch_turn_outcome.await_count == 2)

        # A run's push opens at the answer; the user's own turn opens at its first message, like a chat.
        events = engine.session_mgr.load_events(sid)
        outcomes = [call.kwargs for call in router.dispatch_turn_outcome.await_args_list]
        assert [events[o["event_index"]]["role"] for o in outcomes] == ["assistant", "user"]
        assert events[outcomes[1]["event_index"]]["content"] == "mail 2"
        # The session's latest run is the turn's last run, though the user's message came after it.
        assert active.state.latest_automation_run is not None and active.state.latest_automation_run.data == "mail-2"


async def _flushed_turn(engine: SessionEngine, active: ActiveSession, turns: _Turns) -> asyncio.Task[Any]:
    """Run a first turn with "second" queued behind it, and return the task of the turn its answer starts."""
    sid = active.state.session_id
    await engine.send_message(sid, _text("first"))
    await _until(lambda: turns.prompts)
    await engine.send_message(sid, _text("second"))
    first = active.agent_task
    assert first is not None
    turns.release.set()
    await _until(lambda: active.agent_task is not first and active.agent_task is not None)
    assert active.agent_task is not None
    return active.agent_task


def _second_turn_events(engine: SessionEngine, sid: str) -> list[tuple[str, str]]:
    events = engine.session_mgr.load_events(sid)
    second = next(i for i, e in enumerate(events) if e.get("content") == "second")
    return [(e["role"], e.get("turn_id", "")) for e in events[second:]]


@pytest.mark.anyio
async def test_a_stop_racing_the_flush_keeps_the_flushed_message_in_transcript_and_history(
    tmp_path: Path, db_factory
) -> None:
    """A Stop meant for the turn that just answered lands on the turn the queue started, before it got far."""
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        preparing = asyncio.Event()
        ensure_skill_catalog = engine._ensure_skill_catalog

        async def _slow_catalog(active_: ActiveSession) -> None:
            if turns.prompts:  # the flushed turn: hold it before it gets to its prompt
                preparing.set()
                await asyncio.Event().wait()
            await ensure_skill_catalog(active_)

        engine._ensure_skill_catalog = _slow_catalog
        await _flushed_turn(engine, active, turns)
        await preparing.wait()

        await engine.submit_cancel(sid)

        [(_, turn_id), *rest] = _second_turn_events(engine, sid)
        assert rest[-1] == ("error", turn_id)
        assert any(
            "second" in str(getattr(p, "content", "")) for m in engine.session_mgr.load_history(sid) for p in m.parts
        )
        assert turns.prompts == [["first"]]


@pytest.mark.anyio
async def test_a_flushed_turn_cancelled_before_it_ran_is_closed_like_a_stopped_one(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        await engine.send_message(sid, _text("second"))
        first = active.agent_task
        assert first is not None
        # Runs right after the flush claimed the next turn, before that turn's first step.
        first.add_done_callback(lambda _: active.agent_task.cancel() if active.agent_task is not None else None)

        turns.release.set()
        await _until(lambda: any(e["role"] == "error" for e in engine.session_mgr.load_events(sid)))

        [(_, turn_id), *rest] = _second_turn_events(engine, sid)
        assert rest == [("error", turn_id)]
        assert any(
            "second" in str(getattr(p, "content", "")) for m in engine.session_mgr.load_history(sid) for p in m.parts
        )
        assert turns.prompts == [["first"]]


@pytest.mark.parametrize(
    ("joins", "started"),
    [
        (None, []),  # nothing happened: the stalled queue stays
        ("run", []),  # a run alone never restarts it
        ("message", [["left by a failed turn", "and this"]]),  # a send takes it along
        ("send now", [["left by a failed turn"]]),  # so does a send now
    ],
)
@pytest.mark.anyio
async def test_a_compaction_restarts_a_stalled_queue_only_for_the_user(
    tmp_path: Path, db_factory, joins: str | None, started: list[list[str]]
) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        stalled = engine.session_mgr.enqueue(sid, _text("left by a failed turn"))

        with engine._rewriting_history(active):
            if joins == "run":
                await engine.submit_run(sid, _run("mail 1"))
            elif joins == "message":
                await engine.send_message(sid, _text("and this"))
            elif joins == "send now":
                await engine.send_queued_message_now(sid, stalled.id)

        # The rewrite's end claims the next turn right away or not at all; a claimed turn reaches the agent later.
        if started:
            assert active.agent_task is not None
            await _until(lambda: turns.prompts)
        else:
            assert active.agent_task is None
        assert turns.prompts == started
        assert not any(m.send_now for m in engine.session_mgr.load_queue(sid))


@pytest.mark.anyio
async def test_a_run_queued_during_a_compaction_of_an_idle_session_starts_after_it(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        with pytest.raises(RuntimeError), engine._rewriting_history(active):
            await engine.submit_run(sid, _run("mail 1"))
            raise RuntimeError("the compaction failed")

        await _until(lambda: turns.prompts)
        assert turns.prompts == [["mail 1"]]


def _pushes_waiting(engine: SessionEngine, active: ActiveSession) -> list[str]:
    """A pending push of the previous turn; returns the ids of the pushes the router clears from now on."""
    engine._notification_router = AsyncMock()
    engine._notification_router.clear_notifications = AsyncMock(
        return_value=SimpleNamespace(delivered_subscription_ids={"sub-1"})
    )
    active.pending_notifications = {"done:previous": {"sub-1"}}
    cleared: list[str] = []
    engine._notification_router.clear_notifications.side_effect = lambda **kwargs: (
        cleared.append(kwargs["notif_id"]),
        SimpleNamespace(delivered_subscription_ids={"sub-1"}),
    )[1]
    return cleared


@pytest.mark.parametrize(("queued", "clears"), [("message", True), ("run", False)])
@pytest.mark.anyio
async def test_a_turn_the_queue_starts_clears_pending_pushes_unless_only_runs_waited(
    tmp_path: Path, db_factory, queued: str, clears: bool
) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        if queued == "run":
            await engine.submit_run(sid, _run("mail 1"))
        else:
            await engine.send_message(sid, _text("second"))
        cleared = _pushes_waiting(engine, active)

        turns.release.set()
        await _until(lambda: len(turns.prompts) == 2)
        # Claiming the queued turn scheduled the clear with the session's other background work.
        await asyncio.gather(*tuple(active._pending_sends))

        assert ("done:previous" in cleared) == clears


@pytest.mark.anyio
async def test_a_run_starting_a_turn_leaves_pending_pushes_and_a_retry_clears_them(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        sid = active.state.session_id
        cleared = _pushes_waiting(engine, active)

        await engine.submit_run(sid, _run("mail 1"))
        await _until(lambda: turns.prompts)
        assert "done:previous" not in cleared

        turns.release.set()
        await _finish_turn(active)
        await engine.retry_latest_turn(sid)
        assert "done:previous" in cleared

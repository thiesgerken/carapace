"""The status a session list row shows (needs you, running, unread, failed) and its live updates."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from carapace.models.session import SessionStatus
from carapace.session.engine import SessionEngine
from carapace.spans import Span, SpanStatus
from carapace.ws_models import FinalStatus, TurnMessage
from tests.session_helpers import _drain_background_tasks, _make_engine, _patch_sentinel


def _recording_engine(tmp_path: Path, db_factory: Any) -> tuple[SessionEngine, list[SessionStatus]]:
    """An engine that records the status each change notice announces, as it is at that moment."""
    engine = _make_engine(tmp_path, session_factory=db_factory)
    seen: list[SessionStatus] = []
    engine._on_session_change = lambda sid: seen.append(engine.session_statuses([sid])[sid])
    return engine, seen


async def _run_turn(engine: SessionEngine, sid: str) -> None:
    """Submit a message and wait for its turn task to finish."""
    await engine.send_message(sid, TurnMessage(content="hello"))
    task = engine.get_or_activate(sid).agent_task
    assert task is not None
    await task


def test_a_reply_is_unread_until_the_user_reads_it(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    mgr = engine.session_mgr
    sid = mgr.create_session("user", user="thies").session_id
    assert mgr.unread_sessions([sid]) == set()
    assert mgr.mark_read(sid) is False

    mgr.record_reply(sid, read=False)
    assert mgr.unread_sessions([sid]) == {sid}
    assert mgr.mark_read(sid) is True
    assert mgr.unread_sessions([sid]) == set()
    assert mgr.mark_read(sid) is False  # nothing left to mark: no write

    mgr.record_reply(sid, read=True)
    assert mgr.unread_sessions([sid]) == set()


def test_marking_read_announces_only_the_unread_to_read_transition(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine, seen = _recording_engine(tmp_path, db_factory)
    sid = engine.session_mgr.create_session("user", user="thies").session_id
    engine.session_mgr.record_reply(sid, read=False)

    engine.mark_read(sid)
    engine.mark_read(sid)

    assert seen == [SessionStatus()]


def test_a_turn_announces_running_then_an_unread_reply(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine, seen = _recording_engine(tmp_path, db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        seen_while_running: list[SessionStatus] = []

        async def _turn(*_a: Any, **_kw: Any) -> tuple[list[Any], str, str, None]:
            seen_while_running.extend(seen)
            return [], "ok", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_turn):
            await _run_turn(engine, sid)
        await _drain_background_tasks(active)

        assert seen_while_running == [SessionStatus(running=True)]
        assert seen == [SessionStatus(running=True), SessionStatus(unread=True)]

    with _patch_sentinel():
        asyncio.run(_run())


def test_a_reply_the_user_watches_land_is_read(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine, seen = _recording_engine(tmp_path, db_factory)
        engine._notification_router = AsyncMock()
        engine._notification_router.is_session_actively_handled = MagicMock(return_value=True)
        engine._notification_router.dispatch_turn_outcome = AsyncMock(
            return_value=type("Delivery", (), {"delivered_subscription_ids": set()})()
        )
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)

        async def _turn(*_a: Any, **_kw: Any) -> tuple[list[Any], str, str, None]:
            return [], "ok", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_turn):
            await _run_turn(engine, sid)
        await _drain_background_tasks(active)

        assert seen == [SessionStatus(running=True), SessionStatus()]
        engine._notification_router.is_session_actively_handled.assert_called_with(sid)

    with _patch_sentinel():
        asyncio.run(_run())


def test_an_escalation_announces_needs_you_until_answered(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine, seen = _recording_engine(tmp_path, db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        escalate = engine._make_escalation_cb(active)

        announced = asyncio.Event()

        def _record(session_id: str) -> None:
            seen.append(engine.session_statuses([session_id])[session_id])
            announced.set()

        engine._on_session_change = _record
        task = asyncio.create_task(escalate(sid, "example.com", {"kind": "domain_access", "command": "curl"}))
        await announced.wait()
        assert seen == [SessionStatus(needs_you=True)]

        request_id = active.pending_escalations[0]["request_id"]
        await engine.submit_approval(
            sid, type("Resp", (), {"request_id": request_id, "decision": "allow", "message": None})()
        )
        await task

        assert seen == [SessionStatus(needs_you=True), SessionStatus()]

    with _patch_sentinel():
        asyncio.run(_run())


def _turn_root(turn: int, status: SpanStatus) -> Span:
    started = datetime(2026, 12, 6, 7, tzinfo=UTC) + timedelta(hours=turn)
    return Span(
        span_id=f"root-{turn}",
        parent_id=None,
        kind="turn",
        name="turn",
        started_at=started,
        ended_at=started + timedelta(seconds=5),
        status=status,
    )


def test_a_failed_turn_stays_failed_until_the_user_reads_it_or_the_next_turn_succeeds(
    tmp_path: Path, db_factory
) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    mgr = engine.session_mgr
    sid = mgr.create_session("user", user="thies").session_id

    mgr.save_turn_spans(sid, "t1", [_turn_root(1, "error")])
    mgr.record_reply(sid, read=False)
    assert mgr.failed_sessions([sid]) == {sid}
    assert engine.session_statuses([sid])[sid] == SessionStatus(unread=True, failed=True)

    mgr.mark_read(sid)
    assert mgr.failed_sessions([sid]) == set()

    mgr.save_turn_spans(sid, "t2", [_turn_root(2, "error")])
    mgr.record_reply(sid, read=False)
    mgr.save_turn_spans(sid, "t3", [_turn_root(3, "ok")])
    mgr.record_reply(sid, read=False)
    assert mgr.failed_sessions([sid]) == set()
    assert engine.session_statuses([sid])[sid] == SessionStatus(unread=True)


def test_an_interrupted_turn_is_not_failed(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    mgr = engine.session_mgr
    sid = mgr.create_session("user", user="thies").session_id

    mgr.save_turn_spans(sid, "t1", [_turn_root(1, "interrupted")])
    mgr.record_reply(sid, read=False)

    assert mgr.failed_sessions([sid]) == set()


def test_a_turn_that_raises_is_failed_until_read_and_a_later_ok_turn_keeps_it_clear(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine, seen = _recording_engine(tmp_path, db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id

        async def _raising(*_a: Any, **_kw: Any) -> tuple[list[Any], str, str, None]:
            raise RuntimeError("model went away")

        async def _ok(*_a: Any, **_kw: Any) -> tuple[list[Any], str, str, None]:
            return [], "ok", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_raising):
            await _run_turn(engine, sid)
        assert seen[-1] == SessionStatus(unread=True, failed=True)

        engine.mark_read(sid)
        assert seen[-1] == SessionStatus()

        with patch("carapace.session.engine.run_agent_turn", new=_ok):
            await _run_turn(engine, sid)
        assert seen[-1] == SessionStatus(unread=True)

    with _patch_sentinel():
        asyncio.run(_run())


def test_a_turn_the_agent_reports_failed_is_failed_and_a_reported_success_is_not(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine, seen = _recording_engine(tmp_path, db_factory)
        sid = engine.session_mgr.create_session("user", user="thies", unattended=True).session_id

        async def _task_failed(*_a: Any, **_kw: Any) -> tuple[list[Any], str, str, FinalStatus]:
            return [], "The mailbox was unreachable.", "", "warning"

        async def _task_done(*_a: Any, **_kw: Any) -> tuple[list[Any], str, str, FinalStatus]:
            return [], "Sorted 3 mails.", "", "success"

        with patch("carapace.session.engine.run_agent_turn", new=_task_failed):
            await _run_turn(engine, sid)
        assert seen[-1] == SessionStatus(unread=True, failed=True)

        with patch("carapace.session.engine.run_agent_turn", new=_task_done):
            await _run_turn(engine, sid)
        assert seen[-1] == SessionStatus(unread=True)

    with _patch_sentinel():
        asyncio.run(_run())

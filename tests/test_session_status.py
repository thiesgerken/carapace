"""The status a session list row shows (needs you, running, unread) and its live updates."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from carapace.models.session import SessionStatus
from carapace.session.engine import SessionEngine
from tests.session_helpers import _drain_background_tasks, _make_engine, _patch_sentinel, _until


def _recording_engine(tmp_path: Path, db_factory: Any) -> tuple[SessionEngine, list[SessionStatus]]:
    """An engine that records the status each change notice announces, as it is at that moment."""
    engine = _make_engine(tmp_path, session_factory=db_factory)
    seen: list[SessionStatus] = []
    engine._on_session_change = lambda sid: seen.append(engine.session_statuses([sid])[sid])
    return engine, seen


def test_a_reply_is_unread_until_the_user_reads_it(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    mgr = engine.session_mgr
    sid = mgr.create_session(user="thies").session_id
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
    sid = engine.session_mgr.create_session(user="thies").session_id
    engine.session_mgr.record_reply(sid, read=False)

    engine.mark_read(sid)
    engine.mark_read(sid)

    assert seen == [SessionStatus()]


def test_a_turn_announces_running_then_an_unread_reply(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine, seen = _recording_engine(tmp_path, db_factory)
        sid = engine.session_mgr.create_session(user="thies").session_id
        active = engine.get_or_activate(sid)
        release = asyncio.Event()

        async def _held_turn(*_a: Any, **_kw: Any) -> tuple[list[Any], str, str, None]:
            await release.wait()
            return [], "ok", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_held_turn):
            await engine.submit_message(sid, "hello")
            await _until(lambda: seen)
            assert seen == [SessionStatus(running=True)]
            release.set()
            await _until(lambda: len(seen) == 2)
        await _drain_background_tasks(active)

        assert seen[1] == SessionStatus(unread=True)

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
        sid = engine.session_mgr.create_session(user="thies").session_id
        active = engine.get_or_activate(sid)

        async def _turn(*_a: Any, **_kw: Any) -> tuple[list[Any], str, str, None]:
            return [], "ok", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_turn):
            await engine.submit_message(sid, "hello")
            await _until(lambda: len(seen) == 2)
        await _drain_background_tasks(active)

        assert seen[1] == SessionStatus()
        engine._notification_router.is_session_actively_handled.assert_called_with(sid)

    with _patch_sentinel():
        asyncio.run(_run())


def test_an_escalation_announces_needs_you_until_answered(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine, seen = _recording_engine(tmp_path, db_factory)
        sid = engine.session_mgr.create_session(user="thies").session_id
        active = engine.get_or_activate(sid)
        escalate = engine._make_escalation_cb(active)

        task = asyncio.create_task(escalate(sid, "example.com", {"kind": "domain_access", "command": "curl"}))
        await _until(lambda: seen)
        assert seen == [SessionStatus(needs_you=True)]

        request_id = active.pending_escalations[0]["request_id"]
        await engine.submit_approval(
            sid, type("Resp", (), {"request_id": request_id, "decision": "allow", "message": None})()
        )
        await task

        assert seen == [SessionStatus(needs_you=True), SessionStatus()]

    with _patch_sentinel():
        asyncio.run(_run())

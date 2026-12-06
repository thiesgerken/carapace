"""An automation run's life in the session engine: from its trigger to the end of the turn that answers it."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from carapace.automations import AutomationsStore
from carapace.models.automations import AutomationDefinition, AutomationRunOutcome
from carapace.session import SessionEngine
from carapace.session.types import ActiveSession
from carapace.ws_models import MessageQueued, TurnMessage
from tests.test_message_queue import _run, _session, _text, _Turns, _until


def _automation(engine: SessionEngine) -> None:
    AutomationsStore(engine.session_mgr.session_factory).create_automation(
        AutomationDefinition(id="mail", user="thies", name="Mail router", prompt="Sort it.")
    )


def _triggered(engine: SessionEngine, active: ActiveSession, content: str) -> TurnMessage:
    """A run as the server's trigger writes it: recorded first, then sent with its id."""
    run = _run(content)
    assert run.trigger is not None
    record = engine.session_mgr.runs.create(
        automation_id="mail",
        session_id=active.state.session_id,
        trigger_kind="api",
        triggered_at=run.trigger.triggered_at,
    )
    return run.model_copy(update={"run_id": record.id})


async def _release(active: ActiveSession, turns: _Turns) -> None:
    """Let the running turn answer, and wait until its end (the done callback included) is through."""
    task = active.agent_task
    assert task is not None
    turns.release.set()
    # The turn's own done callback was added first, so it has run when this wait returns.
    await asyncio.wait([task])


def _outcomes(engine: SessionEngine) -> list[AutomationRunOutcome]:
    """Oldest first."""
    return [run.outcome for run in reversed(engine.session_mgr.runs.recent("mail", limit=20))]


@pytest.mark.anyio
async def test_a_run_at_an_idle_session_runs_and_ends_ok(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        _automation(engine)
        await engine.submit_run(active.state.session_id, _triggered(engine, active, "mail 1"))
        await _until(lambda: turns.prompts)

        [running] = engine.session_mgr.runs.recent("mail", limit=1)
        assert running.outcome == "running" and running.started_at is not None and running.turn_id is not None

        await _release(active, turns)

        [run] = engine.session_mgr.runs.recent("mail", limit=1)
        assert (run.outcome, run.turn_id, run.turn_messages) == ("ok", running.turn_id, 1)
        assert run.ended_at is not None


@pytest.mark.anyio
async def test_a_run_at_a_busy_session_waits_queued_then_runs(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        _automation(engine)
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)

        answer = await engine.submit_run(sid, _triggered(engine, active, "mail 1"))

        assert isinstance(answer, MessageQueued)
        assert _outcomes(engine) == ["queued"]
        turns.release.set()
        await _until(lambda: len(turns.prompts) == 2)
        assert _outcomes(engine) == ["running"]


@pytest.mark.anyio
async def test_a_run_recalled_from_the_queue_is_cancelled(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        _automation(engine)
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        answer = await engine.submit_run(sid, _triggered(engine, active, "mail 1"))
        assert isinstance(answer, MessageQueued)

        engine.recall_queued_message(sid, answer.queued_message_id)

        [run] = engine.session_mgr.runs.recent("mail", limit=1)
        assert (run.outcome, run.started_at, run.turn_id) == ("cancelled", None, None)
        assert run.ended_at is not None


@pytest.mark.anyio
async def test_a_stopped_run_is_cancelled(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        _automation(engine)
        await engine.submit_run(active.state.session_id, _triggered(engine, active, "mail 1"))
        await _until(lambda: turns.prompts)

        await engine.submit_cancel(active.state.session_id)

        assert _outcomes(engine) == ["cancelled"]


@pytest.mark.anyio
@pytest.mark.parametrize("end", ["raised", "task_failed"])
async def test_a_run_whose_turn_failed_is_failed(tmp_path: Path, db_factory, end: str) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        _automation(engine)
        turns.fail = end == "raised"
        turns.final_status = "warning" if end == "task_failed" else None
        await engine.submit_run(active.state.session_id, _triggered(engine, active, "mail 1"))
        await _until(lambda: turns.prompts)

        await _release(active, turns)

        assert _outcomes(engine) == ["failed"]


@pytest.mark.anyio
async def test_a_run_cut_off_by_a_shutdown_or_restart_is_failed(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        _automation(engine)
        sid = active.state.session_id
        await engine.submit_run(sid, _triggered(engine, active, "mail 1"))
        await _until(lambda: turns.prompts)
        task = active.agent_task
        assert task is not None

        task.cancel()
        await asyncio.wait([task])
        assert _outcomes(engine) == ["failed"]

        # A hard kill leaves the run running; the next start ends it.
        await engine.submit_run(sid, _triggered(engine, active, "mail 2"))
        await _until(lambda: len(turns.prompts) == 2)
        engine.session_mgr.runs.fail_running()
        assert _outcomes(engine) == ["failed", "failed"]


@pytest.mark.anyio
async def test_runs_and_a_message_of_the_user_in_one_turn_share_it(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        _automation(engine)
        sid = active.state.session_id
        await engine.send_message(sid, _text("first"))
        await _until(lambda: turns.prompts)
        for content in ("mail 1", "mail 2"):
            await engine.submit_run(sid, _triggered(engine, active, content))
        await engine.send_message(sid, _text("and this"))

        turns.release.set()
        await _until(lambda: len(turns.prompts) == 2)

        runs = engine.session_mgr.runs.recent("mail", limit=2)
        assert {run.turn_messages for run in runs} == {3}
        assert len({run.turn_id for run in runs}) == 1


@pytest.mark.anyio
async def test_a_run_follows_a_retry_of_its_turn(tmp_path: Path, db_factory) -> None:
    async with _session(tmp_path, db_factory) as (engine, active, turns):
        _automation(engine)
        sid = active.state.session_id
        turns.fail = True
        await engine.submit_run(sid, _triggered(engine, active, "mail 1"))
        await _until(lambda: turns.prompts)
        await _release(active, turns)
        [failed] = engine.session_mgr.runs.recent("mail", limit=1)
        assert failed.outcome == "failed"

        turns.fail = False
        retried_turn_id = await engine.retry_latest_turn(sid)
        [running] = engine.session_mgr.runs.recent("mail", limit=1)
        assert (running.outcome, running.turn_id, running.ended_at) == ("running", retried_turn_id, None)

        await _release(active, turns)
        assert _outcomes(engine) == ["ok"]

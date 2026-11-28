"""An exec's stdout and stderr reach the client apart, with the call's duration; the agent's text stays as it was."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai import RunContext
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

from carapace.agent.autonomy import AutonomyStreak
from carapace.agent.deps import Deps
from carapace.agent.tools import create_agent
from carapace.builder.skill_builds import SkillBuilds
from carapace.builder.skill_updates import no_fetch_credentials
from carapace.credentials import CredentialRegistry
from carapace.git.store import GitStore
from carapace.models.config import Config
from carapace.models.session import SessionState
from carapace.models.tooling import CapturedStream, ToolResult
from carapace.sandbox.manager import SandboxManager
from carapace.sandbox.runtime import ExecResult
from carapace.security.context import SessionSecurity
from carapace.server.history import HistoryMessage
from carapace.usage import UsageTracker
from tests.session_helpers import _FakeSubscriber, _make_engine, _patch_sentinel


def test_the_agent_reads_stdout_then_stderr_behind_a_marker() -> None:
    assert ExecResult.from_streams(1, "partial\n", "boom\n").output == "partial\n\n[stderr] boom\n"
    assert ExecResult.from_streams(0, "ok\n", "").output == "ok\n"
    unfinished = ExecResult.unfinished(-1, "Error: command timed out (30s)")
    assert (unfinished.output, unfinished.stdout, unfinished.stderr) == ("Error: command timed out (30s)", "", None)


def _deps(tmp_path: Path, exec_result: ExecResult, results: list[ToolResult], *, max_chars: int = 16_000) -> Deps:
    sandbox = MagicMock(spec=SandboxManager)
    sandbox.exec_command = AsyncMock(return_value=exec_result)
    # Where an output past the limit is saved for the agent.
    sandbox.file_write = AsyncMock(return_value=ExecResult(exit_code=0, output="", stdout="", stderr=""))
    return Deps(
        skill_builds=SkillBuilds(None, no_fetch_credentials),
        config=Config.model_validate({"agent": {"tool_output_max_chars": max_chars}}),
        data_dir=tmp_path,
        knowledge_dir=tmp_path,
        session_state=SessionState.now(session_id="s1", unattended=False),
        sandbox=sandbox,
        security=SessionSecurity("s1", unattended=False),
        git_store=MagicMock(spec=GitStore),
        agent_model=MagicMock(spec=Model),
        agent_model_id="anthropic:claude-sonnet-4-6",
        usage_tracker=UsageTracker(),
        autonomy=AutonomyStreak(),
        credential_registry=CredentialRegistry(),
        load_session_events=list,
        tool_result_callback=results.append,
    )


async def _run_exec(deps: Deps) -> str:
    tool = create_agent(deps)._function_toolset.tools["exec"]
    ctx = RunContext(deps=deps, model=MagicMock(spec=Model), usage=RunUsage(), tool_call_approved=True)
    return await tool.function(ctx, command="curl -fsS https://example.com")


@pytest.mark.asyncio
async def test_a_finished_exec_sends_its_streams_apart_and_the_agent_text_unchanged(tmp_path: Path) -> None:
    finished = ExecResult.from_streams(1, "partial\n", "error: 500\n")
    # The sandbox manager appends the exit code for the agent.
    finished = finished.model_copy(update={"output": finished.output + "\n[exit code: 1]"})
    results: list[ToolResult] = []

    text = await _run_exec(_deps(tmp_path, finished, results))

    assert text == "partial\n\n[stderr] error: 500\n\n[exit code: 1]"
    [result] = results
    assert result.output == text
    assert result.stdout == CapturedStream(text="partial\n", omitted_chars=0)
    assert result.stderr == CapturedStream(text="error: 500\n", omitted_chars=0)


@pytest.mark.asyncio
async def test_a_stream_past_the_output_limit_says_how_much_it_cut(tmp_path: Path) -> None:
    results: list[ToolResult] = []

    await _run_exec(_deps(tmp_path, ExecResult.from_streams(0, "x" * 25, "short"), results, max_chars=10))

    [result] = results
    assert result.stdout == CapturedStream(text="x" * 10, omitted_chars=15)
    assert result.stderr == CapturedStream(text="short", omitted_chars=0)


@pytest.mark.asyncio
async def test_an_unfinished_exec_has_no_streams_so_the_client_shows_the_agent_text(tmp_path: Path) -> None:
    results: list[ToolResult] = []

    await _run_exec(_deps(tmp_path, ExecResult.unfinished(-1, "Error: command timed out (30s)"), results))

    [result] = results
    assert result.output == "Error: command timed out (30s)"
    assert (result.stdout, result.stderr) == (None, None)


def test_the_session_saves_and_sends_the_streams_and_the_duration_of_a_recorded_call(
    tmp_path: Path, db_factory: Any
) -> None:
    stdout = CapturedStream(text="partial\n", omitted_chars=0)
    stderr = CapturedStream(text="error: 500\n", omitted_chars=0)

    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session(user="thies").session_id
        active = engine.get_or_activate(sid)
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)

        async def _turn(_user_input: str, deps: Any, *_args: Any, **_kwargs: Any) -> tuple[Any, ...]:
            deps.tool_call_callback("exec", {"command": "curl example.com"}, "", None, None, None, "call-exec", None)
            await asyncio.sleep(0.02)
            deps.tool_result_callback(
                ToolResult(
                    tool="exec", output="…", exit_code=1, model_tool_call_id="call-exec", stdout=stdout, stderr=stderr
                )
            )
            # Without a recorded call there is nothing to measure from.
            deps.tool_result_callback(ToolResult(tool="list_skills", output="none", model_tool_call_id="call-list"))
            return [], "done", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_turn):
            await engine.submit_message(sid, "hello")
            async with asyncio.timeout(5):
                while active.agent_task is not None:
                    await asyncio.sleep(0.01)

        exec_event, list_event = [e for e in engine.session_mgr.load_events(sid) if e["role"] == "tool_result"]
        assert exec_event["duration_ms"] >= 20
        saved = HistoryMessage.model_validate(exec_event)
        assert (saved.stdout, saved.stderr) == (stdout, stderr)
        assert list_event["duration_ms"] is None

        sent_exec, sent_list = sub.tool_results
        assert (sent_exec.stdout, sent_exec.stderr, sent_exec.duration_ms) == (
            stdout,
            stderr,
            exec_event["duration_ms"],
        )
        assert sent_list.duration_ms is None

    with _patch_sentinel():
        asyncio.run(_run())

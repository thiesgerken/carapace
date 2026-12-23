"""An exec's stdout and stderr reach the client apart, with the call's duration; the agent's text stays as it was."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai import RunContext
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

from carapace.agent.autonomy import AutonomyStreak
from carapace.agent.deps import Deps
from carapace.agent.tools import create_agent, exit_code_marker
from carapace.builder.skill_builds import SkillBuilds
from carapace.builder.skill_updates import no_fetch_credentials
from carapace.credentials import CredentialRegistry
from carapace.credentials.redaction import VendedCredentials
from carapace.git.store import GitStore
from carapace.models.config import Config
from carapace.models.session import SessionState
from carapace.models.tooling import CapturedStream, ExecStreams, ToolResult
from carapace.sandbox.manager import SandboxManager
from carapace.sandbox.runtime import ExecResult, SandboxDiedError
from carapace.security.context import SessionSecurity
from carapace.server.history import HistoryMessage
from carapace.usage import UsageTracker
from carapace.ws_models import TurnMessage
from tests.session_helpers import _FakeSubscriber, _make_engine, _patch_sentinel


def test_the_agent_reads_stdout_then_stderr_behind_a_marker() -> None:
    assert ExecResult.from_streams(1, "partial\n", "boom\n").output == "partial\n\n[stderr] boom\n"
    assert ExecResult.from_streams(0, "ok\n", "").output == "ok\n"
    unfinished = ExecResult.unfinished(-1, "Error: command timed out (30s)")
    assert (unfinished.output, unfinished.stdout, unfinished.stderr) == ("Error: command timed out (30s)", "", None)


def test_the_agent_never_reads_an_empty_output() -> None:
    assert ExecResult.from_streams(0, "", "").for_agent().output == "(no output)"


def test_the_exit_code_marker_names_the_signal_that_ended_the_command() -> None:
    assert exit_code_marker(0) is None
    assert exit_code_marker(1) == "[exit code: 1]"
    assert exit_code_marker(-1) == "[exit code: -1]"
    assert exit_code_marker(137) == "[exit code: 137 (SIGKILL)]"
    assert exit_code_marker(255) == "[exit code: 255]"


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
        session_state=SessionState.now(origin="user", session_id="s1", unattended=False),
        sandbox=sandbox,
        security=SessionSecurity("s1", unattended=False),
        git_store=MagicMock(spec=GitStore),
        agent_model=MagicMock(spec=Model),
        agent_model_id="anthropic:claude-sonnet-4-6",
        usage_tracker=UsageTracker(),
        autonomy=AutonomyStreak(),
        credential_registry=CredentialRegistry(),
        vended_credentials=VendedCredentials(),
        load_session_events=list,
        save_session_state=lambda: None,
        record_skill_use=lambda _skill: None,
        move_session=AsyncMock(),
        tool_result_callback=results.append,
    )


async def _run_exec(deps: Deps) -> str:
    tool = create_agent(deps)._function_toolset.tools["exec"]
    ctx = RunContext(deps=deps, model=MagicMock(spec=Model), usage=RunUsage(), tool_call_approved=True)
    return await tool.function(ctx, command="curl -fsS https://example.com")


@pytest.mark.asyncio
async def test_a_finished_exec_sends_its_streams_apart_and_the_agent_text_unchanged(tmp_path: Path) -> None:
    finished = ExecResult.from_streams(1, "partial\n", "error: 500\n").for_agent()
    results: list[ToolResult] = []

    text = await _run_exec(_deps(tmp_path, finished, results))

    assert text == "partial\n\n[stderr] error: 500\n\n[exit code: 1]"
    [result] = results
    assert result.output == text
    assert result.streams == ExecStreams(
        stdout=CapturedStream(text="partial\n", omitted_chars=0),
        stderr=CapturedStream(text="error: 500\n", omitted_chars=0),
        notes=[],
    )


@pytest.mark.asyncio
async def test_a_stream_past_the_output_limit_says_how_much_it_cut(tmp_path: Path) -> None:
    results: list[ToolResult] = []

    await _run_exec(_deps(tmp_path, ExecResult.from_streams(0, "x" * 25, "short"), results, max_chars=10))

    [result] = results
    assert result.streams is not None
    assert (result.streams.stdout, result.streams.stderr) == (
        CapturedStream(text="x" * 10, omitted_chars=15),
        CapturedStream(text="short", omitted_chars=0),
    )
    # The agent's text was cut too, and saved for it to read in full.
    [spill] = result.streams.notes
    assert spill.startswith("Full output saved to /tmp/carapace-tool-output/s1/")


@pytest.mark.asyncio
async def test_the_notes_the_agent_reads_below_the_output_reach_the_client_as_data(tmp_path: Path) -> None:
    hint = "[carapace] Skill commands are still being installed in this sandbox."
    ran = ExecResult.from_streams(127, "", "bash: weather: command not found\n")
    ran = ran.model_copy(update={"notes": [hint], "leftover_processes_killed": 2}).for_agent()
    results: list[ToolResult] = []

    text = await _run_exec(_deps(tmp_path, ran, results))

    killed = "Killed 2 leftover process(es) from earlier commands."
    assert text == f"\n[stderr] bash: weather: command not found\n\n{hint}\n{killed}\n[exit code: 127]"
    [result] = results
    assert result.streams is not None
    assert result.streams.notes == [hint, killed]


@pytest.mark.asyncio
async def test_a_command_the_sandbox_died_under_ends_the_turn_with_what_happened(tmp_path: Path) -> None:
    ran = ExecResult.from_streams(137, "x" * 50_000 + "building with s3cret-value", "")
    ran = ran.model_copy(update={"container_died": "it ran out of memory (limit 2Gi)"}).for_agent()
    results: list[ToolResult] = []
    deps = _deps(tmp_path, ran, results)
    deps.vended_credentials.record("bw/shop", "password", "s3cret-value")

    with pytest.raises(SandboxDiedError) as died:
        await _run_exec(deps)

    assert str(died.value) == (
        "The turn stopped because the sandbox container died during a command: it ran out of memory (limit 2Gi)."
    )
    assert "it ran out of memory (limit 2Gi)" in died.value.agent_message
    assert "Command that was running: curl -fsS https://example.com" in died.value.agent_message
    assert died.value.agent_message.endswith("xbuilding with [REDACTED:bw/shop]")
    assert len(died.value.agent_message) < 3000
    # Nothing is saved to the dead sandbox, and the turn closes the call itself.
    deps.sandbox.file_write.assert_not_awaited()
    assert results == []


@pytest.mark.asyncio
async def test_an_unfinished_exec_has_no_streams_so_the_client_shows_the_agent_text(tmp_path: Path) -> None:
    results: list[ToolResult] = []

    await _run_exec(_deps(tmp_path, ExecResult.unfinished(-1, "Error: command timed out (30s)"), results))

    [result] = results
    assert result.output == "Error: command timed out (30s)\n[exit code: -1]"
    assert result.streams is None


@pytest.mark.asyncio
async def test_the_output_limit_never_cuts_the_notes_or_the_exit_code(tmp_path: Path) -> None:
    hint = "[carapace] Skill commands are still being installed in this sandbox."
    killed = ExecResult.from_streams(137, "clean looking output\n" * 10, "")
    killed = killed.model_copy(update={"leftover_processes_killed": 1, "notes": [hint]}).for_agent()
    results: list[ToolResult] = []

    text = await _run_exec(_deps(tmp_path, killed, results, max_chars=50))

    assert "[Output truncated" in text
    assert text.endswith(f"]\n{hint}\nKilled 1 leftover process(es) from earlier commands.\n[exit code: 137 (SIGKILL)]")
    [result] = results
    assert result.output == text


def test_the_session_saves_and_sends_the_streams_skill_icon_and_duration_of_a_recorded_call(
    tmp_path: Path, db_factory: Any
) -> None:
    streams = ExecStreams(
        stdout=CapturedStream(text="partial\n", omitted_chars=0),
        stderr=CapturedStream(text="error: 500\n", omitted_chars=0),
        notes=["Killed 1 leftover process(es) from earlier commands."],
    )

    # The call is recorded at 100.0 s and returns at 100.25 s; the session reads no other clock.
    clock = SimpleNamespace(monotonic=MagicMock(side_effect=[100.0, 100.25]))

    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)

        async def _turn(_user_input: str, deps: Any, *_args: Any, **_kwargs: Any) -> tuple[Any, ...]:
            deps.tool_call_callback("exec", {"command": "curl example.com"}, "", None, None, None, "call-exec", None)
            deps.tool_result_callback(
                ToolResult(tool="exec", output="…", exit_code=1, model_tool_call_id="call-exec", streams=streams)
            )
            # Without a recorded call there is nothing to measure from.
            deps.tool_result_callback(ToolResult(tool="list_skills", output="none", model_tool_call_id="call-list"))
            deps.tool_result_callback(
                ToolResult(tool="read_skill", output="…", model_tool_call_id="call-read", skill_icon="🧭")
            )
            return [], "done", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_turn), patch("carapace.session.turns.time", clock):
            await engine.send_message(sid, TurnMessage(content="hello"))
            turn = engine.get_or_activate(sid).agent_task
            assert turn is not None
            await asyncio.wait_for(turn, timeout=5)

        exec_event, list_event, read_event = [
            e for e in engine.session_mgr.load_events(sid) if e["role"] == "tool_result"
        ]
        assert exec_event["duration_ms"] == 250
        saved = HistoryMessage.model_validate(exec_event)
        assert saved.streams == streams
        assert list_event["duration_ms"] is None
        assert HistoryMessage.model_validate(read_event).skill_icon == "🧭"

        sent_exec, sent_list, sent_read = sub.tool_results
        assert (sent_exec.streams, sent_exec.duration_ms) == (streams, exec_event["duration_ms"])
        assert sent_list.duration_ms is None
        assert sent_read.skill_icon == "🧭"

    with _patch_sentinel():
        asyncio.run(_run())

"""Usage is recorded response by response and saved after every change, so a kill keeps what finished."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.usage import RequestUsage

from carapace.models.session import SessionBudget
from carapace.security.context import SENTINEL_VERDICT_TOOL, SentinelVerdict, SessionSecurity
from carapace.security.sentinel import Sentinel
from carapace.session import SessionEngine
from carapace.usage import (
    RunUsageRecorder,
    UsageTracker,
    provider_cost_usd_from_messages,
    split_provider_compaction_usage,
)
from carapace.ws_models import TurnMessage
from tests.fake_skill_builds import fake_skill_builds
from tests.model_entries import model_entry
from tests.session_helpers import _make_engine, _patch_sentinel, _until

from .streaming_model import ReplayStreamModel

# The second one compacted provider-side: pydantic-ai adds that into the totals and keeps it in the details.
_RESPONSES = [
    ModelResponse(
        parts=[ToolCallPart("work", {"n": 0})],
        usage=RequestUsage(input_tokens=1000, output_tokens=50, cache_read_tokens=800),
        provider_details={"cost": "0.01"},
    ),
    ModelResponse(
        parts=[ToolCallPart("work", {"n": 1})],
        usage=RequestUsage(
            input_tokens=3000,
            output_tokens=300,
            cache_write_tokens=500,
            details={
                "compaction_iterations": 1,
                "compaction_input_tokens": 1500,
                "compaction_cache_creation_input_tokens": 500,
                "compaction_output_tokens": 200,
            },
        ),
        provider_details={"cost": "0.05"},
    ),
    ModelResponse(parts=[TextPart("done")], usage=RequestUsage(input_tokens=1200, output_tokens=20)),
]


def _agent() -> Agent[None, str]:
    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return _RESPONSES[sum(isinstance(m, ModelResponse) for m in messages)]

    agent = Agent(ReplayStreamModel(respond))

    @agent.tool_plain
    def work(n: int) -> str:
        return f"worked {n}"

    return agent


async def test_recording_each_response_adds_up_to_recording_the_run_at_its_end() -> None:
    tracker = UsageTracker()
    changes: list[int] = []
    tracker.observe(lambda: changes.append(tracker.models["test:m"].requests))
    recorder = RunUsageRecorder(tracker, model_entry("test:m"), "agent")

    result = await _agent().run("start", capabilities=[recorder])
    recorder.record_growth(result.usage)

    expected = UsageTracker()
    own, compaction = split_provider_compaction_usage(result.usage)
    assert compaction is not None
    expected.record(
        model_entry("test:m"), "agent", own, cost_usd=provider_cost_usd_from_messages(result.all_messages())
    )
    expected.record(model_entry("test:m"), "compaction", compaction)
    assert tracker.model_dump() == expected.model_dump()
    assert tracker.models["test:m"].cost_usd == Decimal("0.06")
    # Counted as each response arrived, not only at the end.
    assert len(changes) > 2 and changes[-1] == 3


def _engine(tmp_path: Path, db_factory, respond) -> SessionEngine:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    engine._model_factory = lambda _name, *, user: ReplayStreamModel(respond)
    return engine


def _blocking_turn(tmp_path: Path, db_factory):
    """An engine whose agent made one request, 1000 input tokens, and now waits in a read that never ends."""

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[ToolCallPart("read", {"path": "a"}, tool_call_id="c1")],
            usage=RequestUsage(input_tokens=1000, output_tokens=10),
        )

    async def read(_session_id: str, _path: str, **_kwargs: object) -> str:
        await asyncio.Event().wait()
        return ""

    engine = _engine(tmp_path, db_factory, respond)
    engine.sandbox_mgr.file_read = read  # type: ignore[method-assign]
    return engine


async def test_a_kill_during_a_turn_keeps_the_usage_of_its_finished_requests(tmp_path: Path, db_factory) -> None:
    engine = _blocking_turn(tmp_path, db_factory)
    sid = engine.session_mgr.create_session("user", user="thies").session_id
    with _patch_sentinel():
        active = engine.get_or_activate(sid)
        await engine.send_message(sid, TurnMessage(content="read a"))
        await _until(lambda: "c1" in active.running_tool_calls)

    # Read as a new process would: the turn has not ended, nothing waited for it.
    saved = engine.session_mgr.load_usage(sid)
    assert (saved.categories["agent"].input_tokens, saved.categories["agent"].output_tokens) == (1000, 10)

    assert active.agent_task is not None
    active.agent_task.cancel()


async def test_budget_checks_during_a_turn_see_the_agents_spend_so_far(tmp_path: Path, db_factory) -> None:
    engine = _blocking_turn(tmp_path, db_factory)
    sid = engine.session_mgr.create_session("user", user="thies", budget=SessionBudget(input_tokens=500)).session_id
    with _patch_sentinel():
        active = engine.get_or_activate(sid)
        await engine.send_message(sid, TurnMessage(content="read a"))
        await _until(lambda: "c1" in active.running_tool_calls)

    # What the sentinel, compaction and sandbox calls check before their own LLM requests.
    error = engine._budget_exceeded_error(active)
    assert error is not None and "input" in str(error).lower()

    assert active.agent_task is not None
    active.agent_task.cancel()


def _sentinel(tmp_path: Path, respond, *, timeout: timedelta = timedelta(seconds=30)) -> Sentinel:
    skill_builds, _fake = fake_skill_builds("matrix", {"SKILL.md": "# Matrix"})
    return Sentinel(
        model_entry_resolver=model_entry,
        model="test:model",
        user="thies",
        knowledge_dir=tmp_path,
        skill_builds=skill_builds,
        llm_slots=None,
        timeout=timeout,
        model_factory=lambda _name, *, user: ReplayStreamModel(respond),
    )


# An evaluation that reads a skill file first, compacting provider-side on the way, then decides.
_READ = ModelResponse(
    parts=[ToolCallPart("read_skill_file", {"skill_name": "matrix", "path": "SKILL.md"})],
    usage=RequestUsage(
        input_tokens=2000,
        output_tokens=40,
        details={"compaction_iterations": 1, "compaction_input_tokens": 700, "compaction_output_tokens": 30},
    ),
    provider_details={"cost": "0.02"},
)
_VERDICT = ModelResponse(
    parts=[ToolCallPart(SENTINEL_VERDICT_TOOL, {"decision": "allow", "explanation": "fine"})],
    usage=RequestUsage(input_tokens=2100, output_tokens=60),
    provider_details={"cost": "0.03"},
)


async def _evaluate(sentinel: Sentinel, tracker: UsageTracker) -> SentinelVerdict:
    return await sentinel.evaluate_domain_access(
        SessionSecurity("s1"), ["matrix.example.org"], "matrix-tx send", follow_up=False, usage_tracker=tracker
    )


async def test_a_sentinel_evaluation_counts_each_request_with_its_split_and_cost(tmp_path: Path) -> None:
    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return _READ if sum(isinstance(m, ModelResponse) for m in messages) == 0 else _VERDICT

    tracker = UsageTracker()
    assert (await _evaluate(_sentinel(tmp_path, respond), tracker)).decision == "allow"

    sentinel, compaction = tracker.categories["sentinel"], tracker.categories["compaction"]
    assert (sentinel.input_tokens, sentinel.output_tokens, sentinel.requests) == (3400, 70, 2)
    assert (compaction.input_tokens, compaction.output_tokens) == (700, 30)
    assert sentinel.cost_usd == Decimal("0.05")


async def test_a_sentinel_evaluation_that_times_out_keeps_its_finished_requests(tmp_path: Path) -> None:
    async def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        if sum(isinstance(m, ModelResponse) for m in messages) == 0:
            return _READ
        await asyncio.Event().wait()
        return _VERDICT

    tracker = UsageTracker()
    verdict = await _evaluate(_sentinel(tmp_path, respond, timeout=timedelta(seconds=0.5)), tracker)

    assert verdict.decision == "deny"
    assert tracker.categories["sentinel"].input_tokens == 1300
    assert tracker.categories["sentinel"].cost_usd == Decimal("0.02")


async def test_a_sentinel_evaluation_that_fails_keeps_its_finished_requests(tmp_path: Path) -> None:
    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        if sum(isinstance(m, ModelResponse) for m in messages) == 0:
            return _READ
        raise RuntimeError("provider down")

    tracker = UsageTracker()
    with pytest.raises(RuntimeError, match="provider down"):
        await _evaluate(_sentinel(tmp_path, respond), tracker)

    assert tracker.categories["sentinel"].input_tokens == 1300
    assert tracker.categories["compaction"].input_tokens == 700

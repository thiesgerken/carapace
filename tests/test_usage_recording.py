"""Usage is recorded response by response and saved after every change, so a kill keeps what finished."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path

from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.usage import RequestUsage

from carapace.models.session import SessionBudget
from carapace.session import SessionEngine
from carapace.usage import (
    RunUsageRecorder,
    UsageTracker,
    provider_cost_usd_from_messages,
    split_provider_compaction_usage,
)
from carapace.ws_models import TurnMessage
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
    recorder = RunUsageRecorder(tracker, "test:m", "agent")

    result = await _agent().run("start", capabilities=[recorder])
    recorder.record_growth(result.usage)

    expected = UsageTracker()
    own, compaction = split_provider_compaction_usage(result.usage)
    assert compaction is not None
    expected.record("test:m", "agent", own, cost_usd=provider_cost_usd_from_messages(result.all_messages()))
    expected.record("test:m", "compaction", compaction)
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

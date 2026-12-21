"""Capture and persistence of the latest LLM context per session and agent role."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent, ToolOutput
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    PartStartEvent,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai.usage import RequestUsage

from carapace.builder.skill_builds import SkillBuilds
from carapace.builder.skill_updates import no_fetch_credentials
from carapace.security.context import SENTINEL_VERDICT_TOOL, SessionSecurity
from carapace.security.sentinel import Sentinel
from carapace.session.engine import SessionEngine
from carapace.session.types import ActiveSession
from carapace.usage import (
    LlmRequestLogCapability,
    LlmRequestState,
    ModelUsage,
    RequestCost,
    note_llm_stream_event,
    price_for_usage,
)
from tests.model_entries import model_entry
from tests.session_helpers import _FakeSubscriber, _make_engine, _patch_sentinel
from tests.streaming_model import ReplayStreamModel


def _reply(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
    return ModelResponse(parts=[TextPart("pong")])


def _fail(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
    raise RuntimeError("boom")


async def _overload_mid_stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
    yield "Checking the"
    raise RuntimeError("overloaded")


class TaskReport(BaseModel):
    summary: str


def _agent(model: FunctionModel, model_id: str = "test:model") -> Agent[None, str]:
    agent = Agent(
        model,
        instructions="Be terse.",
        capabilities=[LlmRequestLogCapability(source="agent", model=model_entry(model_id))],
    )

    @agent.tool_plain
    def lookup(key: str) -> str:
        return key

    return agent


def _sentinel(tmp_path: Path, model: FunctionModel, *, timeout: timedelta) -> Sentinel:
    (tmp_path / "skills").mkdir(exist_ok=True)
    return Sentinel(
        model_entry_resolver=model_entry,
        model="test:model",
        user="thies",
        knowledge_dir=tmp_path,
        skill_builds=SkillBuilds(None, no_fetch_credentials),
        llm_slots=None,
        timeout=timeout,
        model_factory=lambda _name, *, user: model,
    )


def _session(tmp_path: Path, db_factory) -> tuple[SessionEngine, ActiveSession, _FakeSubscriber]:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        active = engine.get_or_activate(state.session_id)
    subscriber = _FakeSubscriber()
    active.subscribers.append(subscriber)
    return engine, active, subscriber


@pytest.mark.asyncio
async def test_completed_request_persists_what_was_sent_and_the_response(tmp_path: Path, db_factory) -> None:
    engine, active, subscriber = _session(tmp_path, db_factory)

    with engine.llm_request_recording(active):
        await _agent(ReplayStreamModel(_reply)).run("ping")

    context = engine.session_mgr.load_llm_context(active.state.session_id, "agent")
    assert context is not None
    assert context.status == "completed"
    assert [part.content for part in context.instructions] == ["Be terse."]
    assert [tool.name for tool in context.tool_definitions] == ["lookup"]
    assert isinstance(context.messages[-1].parts[0], UserPromptPart)
    assert context.messages[-1].parts[0].content == "ping"
    assert context.response is not None and context.response.parts == [TextPart("pong")]
    assert subscriber.llm_context_updates == [
        ("agent", context.request_id, "running"),
        ("agent", context.request_id, "completed"),
    ]


@pytest.mark.asyncio
async def test_request_record_keeps_cache_tokens(tmp_path: Path, db_factory) -> None:
    engine, active, _ = _session(tmp_path, db_factory)
    usage = RequestUsage(input_tokens=1000, output_tokens=20, cache_read_tokens=800, cache_write_tokens=150)

    def reply(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("pong")], usage=usage)

    with engine.llm_request_recording(active):
        await _agent(ReplayStreamModel(reply)).run("ping")

    [record] = engine.session_mgr.load_llm_request_log(active.state.session_id).records
    assert (record.input_tokens, record.cache_read_tokens, record.cache_write_tokens) == (1000, 800, 150)


@pytest.mark.asyncio
async def test_failed_request_keeps_its_context_with_the_error(tmp_path: Path, db_factory) -> None:
    engine, active, _subscriber = _session(tmp_path, db_factory)

    with engine.llm_request_recording(active), pytest.raises(RuntimeError):
        await _agent(ReplayStreamModel(_fail)).run("ping")

    context = engine.session_mgr.load_llm_context(active.state.session_id, "agent")
    assert context is not None
    assert (context.status, context.error, context.response) == ("failed", "RuntimeError: boom", None)
    assert context.messages


@pytest.mark.asyncio
async def test_sentinel_timeout_marks_its_context_failed(
    tmp_path: Path, db_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, active, _subscriber = _session(tmp_path, db_factory)
    deadline = asyncio.timeout(None)

    async def _hang_past_the_deadline(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        # The request expires the deadline itself, so it is in flight for sure. A short real deadline
        # fires before the request has started when the runner is busy, and then there is no context.
        deadline.reschedule(asyncio.get_running_loop().time())
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    sentinel = _sentinel(tmp_path, ReplayStreamModel(_hang_past_the_deadline), timeout=timedelta(hours=1))
    # This reaches every `asyncio.timeout` call while the test runs. Only the evaluation makes one; a second
    # caller would fail loudly on entering the same deadline again.
    monkeypatch.setattr("carapace.security.sentinel.asyncio.timeout", lambda _delay: deadline)

    with engine.llm_request_recording(active):
        verdict = await sentinel.evaluate_domain_access(
            SessionSecurity("s"), ["example.com"], "echo hi", follow_up=False
        )

    context = engine.session_mgr.load_llm_context(active.state.session_id, "sentinel")
    assert context is not None
    assert context.status == "failed"
    assert context.error == verdict.explanation
    assert context.messages


@pytest.mark.asyncio
async def test_agent_error_mid_stream_marks_its_context_failed(tmp_path: Path, db_factory) -> None:
    """Streamed, the request only sees a cancellation; the run's error reaches it through ``on_run_error``."""
    engine, active, _subscriber = _session(tmp_path, db_factory)

    async def _streaming_turn(user_input: str, *_args: Any, **_kwargs: Any) -> None:
        async def _drain(_ctx: Any, events: AsyncIterator[Any]) -> None:
            async for _event in events:
                pass

        await _agent(FunctionModel(stream_function=_overload_mid_stream)).run(user_input, event_stream_handler=_drain)

    with patch("carapace.session.engine.run_agent_turn", new=_streaming_turn), pytest.raises(RuntimeError):
        await engine._execute_agent_turn(
            active,
            "ping",
            None,  # pyrefly: ignore[bad-argument-type]
            [],
            send_approval_request=lambda _request: asyncio.sleep(0),
            collect_approvals=lambda _ids: asyncio.sleep(0, {}),
            on_messages_snapshot=lambda _messages: None,
            on_assistant_text=lambda _text: asyncio.sleep(0),
        )

    context = engine.session_mgr.load_llm_context(active.state.session_id, "agent")
    assert context is not None
    assert (context.status, context.error) == ("failed", "RuntimeError: overloaded")


@pytest.mark.asyncio
async def test_sentinel_timeout_between_requests_leaves_the_completed_context_alone(tmp_path: Path, db_factory) -> None:
    engine, active, _subscriber = _session(tmp_path, db_factory)

    def _call_tool(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart("tool_cut_by_timeout", {})])

    # The tool raises the sentinel's TimeoutError itself, so it lands between the requests for sure. A short
    # real deadline would race the first request's bookkeeping on a slow runner; this one must just never fire.
    sentinel = _sentinel(tmp_path, ReplayStreamModel(_call_tool), timeout=timedelta(hours=1))

    @sentinel._agent.tool_plain
    async def tool_cut_by_timeout() -> str:
        raise TimeoutError

    with engine.llm_request_recording(active):
        verdict = await sentinel.evaluate_domain_access(
            SessionSecurity("s"), ["example.com"], "echo hi", follow_up=False
        )

    assert "timed out" in verdict.explanation
    context = engine.session_mgr.load_llm_context(active.state.session_id, "sentinel")
    assert context is not None
    assert (context.status, context.error) == ("completed", None)


@pytest.mark.asyncio
async def test_each_role_keeps_only_its_latest_context(tmp_path: Path, db_factory) -> None:
    engine, active, subscriber = _session(tmp_path, db_factory)

    with engine.llm_request_recording(active):
        await _agent(ReplayStreamModel(_reply)).run("first")
        await _agent(ReplayStreamModel(_reply)).run("second")

    context = engine.session_mgr.load_llm_context(active.state.session_id, "agent")
    assert context is not None
    assert context.request_id == subscriber.llm_context_updates[-1][1]
    assert context.messages[-1].parts[0].content == "second"
    assert engine.session_mgr.load_llm_context(active.state.session_id, "titler") is None


def test_compaction_context_names_what_it_compacted() -> None:
    with pytest.raises(ValueError):
        LlmRequestLogCapability(source="compaction", model=model_entry("test:model"))
    with pytest.raises(ValueError):
        LlmRequestLogCapability(source="agent", model=model_entry("test:model"), compaction_target="agent")


def _priced_reply(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
    return ModelResponse(
        parts=[TextPart("pong")],
        usage=RequestUsage(input_tokens=10_000, output_tokens=500, cache_read_tokens=2_000),
        provider_details={"cost": 0.01},
    )


@pytest.mark.parametrize(
    ("model_id", "billed"),
    [("anthropic:claude-sonnet-4-6", True), ("openai-codex:gpt-5.5", False)],
)
@pytest.mark.asyncio
async def test_completed_context_is_priced_with_the_carapace_model_id(
    tmp_path: Path, db_factory, model_id: str, billed: bool
) -> None:
    engine, active, _subscriber = _session(tmp_path, db_factory)

    with engine.llm_request_recording(active):
        await _agent(ReplayStreamModel(_priced_reply, model_name="claude-sonnet-4-6-20260101"), model_id).run("ping")

    context = engine.session_mgr.load_llm_context(active.state.session_id, "agent")
    assert context is not None
    assert context.model_name == model_id
    expected = price_for_usage(
        model_entry(model_id).origin,
        ModelUsage(input_tokens=10_000, output_tokens=500, cache_read_tokens=2_000, cost_usd=Decimal("0.01")),
    )
    assert expected is not None and expected > Decimal("0.01")
    assert context.cost == RequestCost(
        cost_usd=expected if billed else Decimal(0), equivalent_cost_usd=expected, provider_cost_usd=Decimal("0.01")
    )
    [record] = engine.session_mgr.load_llm_request_log(active.state.session_id).records
    assert record.model_name == model_id and record.cost == context.cost


@pytest.mark.asyncio
async def test_unpriced_or_failed_requests_carry_no_cost(tmp_path: Path, db_factory) -> None:
    engine, active, _subscriber = _session(tmp_path, db_factory)

    with engine.llm_request_recording(active):
        await _agent(ReplayStreamModel(_reply)).run("ping")
    unpriced = engine.session_mgr.load_llm_context(active.state.session_id, "agent")
    with engine.llm_request_recording(active), pytest.raises(RuntimeError):
        await _agent(ReplayStreamModel(_fail), "anthropic:claude-sonnet-4-6").run("ping")
    failed = engine.session_mgr.load_llm_context(active.state.session_id, "agent")

    assert unpriced is not None and unpriced.cost == RequestCost(
        cost_usd=None, equivalent_cost_usd=None, provider_cost_usd=None
    )
    assert failed is not None and failed.cost is None


@pytest.mark.asyncio
async def test_a_tool_call_response_records_when_its_first_token_arrived(tmp_path: Path, db_factory) -> None:
    engine, active, _subscriber = _session(tmp_path, db_factory)

    async def stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="lookup", json_args='{"key": "a"}', tool_call_id="c1")}
        else:
            yield "done"

    with engine.llm_request_recording(active):
        await _agent(FunctionModel(stream_function=stream)).run("ping")

    call, answer = engine.session_mgr.load_llm_request_log(active.state.session_id).records
    assert call.started_at and call.first_token_at and call.completed_at
    assert call.started_at <= call.first_token_at <= call.completed_at
    assert call.first_text_at is None
    assert answer.first_token_at is not None and answer.first_token_at == answer.first_text_at


async def _stream_lookup_in_pieces(
    messages: list[ModelMessage], _info: AgentInfo
) -> AsyncIterator[str | DeltaToolCalls]:
    if len(messages) == 1:
        yield {0: DeltaToolCall(name="lookup", json_args='{"key": ', tool_call_id="c1")}
        yield {0: DeltaToolCall(json_args='"abc')}
        yield {0: DeltaToolCall(json_args='def"}')}
    else:
        yield "done"


@pytest.mark.asyncio
async def test_writing_a_tool_call_shows_as_its_own_phase_with_the_tool_name(tmp_path: Path, db_factory) -> None:
    engine, active, subscriber = _session(tmp_path, db_factory)

    # The real interval passes between two pieces when the runner is busy.
    with (
        patch("carapace.session.usage_budget.LLM_PROGRESS_INTERVAL_S", float("inf")),
        engine.llm_request_recording(active),
    ):
        await _agent(FunctionModel(stream_function=_stream_lookup_in_pieces)).run("ping")

    # The arguments' later pieces only move the counter, within the throttle interval: no update.
    activity = [(a.phase, a.tool_name, a.streamed_chars) for a in subscriber.llm_activity_updates if a is not None]
    assert activity == [
        ("processing_prompt", None, 0),
        ("tool_call", "lookup", len('{"key": ')),
        ("processing_prompt", None, 0),
        ("generating", None, len("done")),
    ]


@pytest.mark.asyncio
async def test_streamed_chars_reach_the_client_once_the_throttle_interval_passed(tmp_path: Path, db_factory) -> None:
    engine, active, subscriber = _session(tmp_path, db_factory)

    saved: list[str] = []
    save = engine.session_mgr.save_llm_request_state
    with (
        patch("carapace.session.usage_budget.LLM_PROGRESS_INTERVAL_S", 0),
        patch.object(
            engine.session_mgr, "save_llm_request_state", lambda sid, st: (saved.append(st.phase), save(sid, st))
        ),
        engine.llm_request_recording(active),
    ):
        await _agent(FunctionModel(stream_function=_stream_lookup_in_pieces)).run("ping")

    counts = [a.streamed_chars for a in subscriber.llm_activity_updates if a is not None and a.phase == "tool_call"]
    assert counts == [len('{"key": '), len('{"key": "abc'), len('{"key": "abcdef"}')]
    # Counter ticks are only sent: a reconnect after a restart needs the phase alone.
    assert saved == ["processing_prompt", "tool_call", "processing_prompt", "generating"]


@pytest.mark.asyncio
async def test_writing_an_output_tool_call_is_generating_the_answer(tmp_path: Path, db_factory) -> None:
    engine, active, subscriber = _session(tmp_path, db_factory)

    async def report(_messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        yield {0: DeltaToolCall(name=info.output_tools[0].name, json_args='{"summary": "all done"}', tool_call_id="c1")}

    agent = Agent(
        FunctionModel(stream_function=report),
        output_type=ToolOutput(TaskReport, name="task_done"),
        capabilities=[LlmRequestLogCapability(source="agent", model=model_entry("test:model"))],
    )
    with engine.llm_request_recording(active):
        await agent.run("ping")

    activity = [(a.phase, a.tool_name) for a in subscriber.llm_activity_updates if a is not None]
    assert activity == [("processing_prompt", None), ("generating", None)]


def test_a_new_phase_drops_the_previous_calls_tool_name() -> None:
    state = LlmRequestState(request_id="r", source="agent", started_at=datetime.now(tz=UTC))
    note_llm_stream_event(state, PartStartEvent(index=0, part=ToolCallPart("lookup", '{"key"')))
    assert (state.phase, state.tool_name) == ("tool_call", "lookup")
    note_llm_stream_event(state, PartStartEvent(index=1, part=TextPart("found it")))
    assert (state.phase, state.tool_name, state.streamed_chars) == ("generating", None, len('{"key"') + len("found it"))


@pytest.mark.asyncio
async def test_sentinel_streams_so_its_requests_record_their_phases(tmp_path: Path, db_factory) -> None:
    engine, active, _subscriber = _session(tmp_path, db_factory)

    def verdict(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[
                ThinkingPart("harmless"),
                ToolCallPart(SENTINEL_VERDICT_TOOL, {"decision": "allow", "explanation": "x"}),
            ]
        )

    sentinel = _sentinel(tmp_path, ReplayStreamModel(verdict), timeout=timedelta(seconds=5))
    with engine.llm_request_recording(active):
        await sentinel.evaluate_domain_access(SessionSecurity("s"), ["example.com"], "echo hi", follow_up=False)

    [record] = engine.session_mgr.load_llm_request_log(active.state.session_id).records
    assert record.source == "sentinel"
    assert record.first_token_at is not None and record.first_token_at == record.first_thinking_at
    assert record.last_thinking_at is not None and record.first_text_at is None

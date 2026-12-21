from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from loguru import logger
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.profiles.anthropic import ANTHROPIC_THINKING_BUDGET_MAP
from pydantic_ai.usage import RequestUsage

from carapace.memory.budget import estimate_cost
from carapace.memory.handlers import SESSION_EXTRACT_OUTPUT_CAP, SessionExtractHandler, TaskHandler, TaskRunError
from carapace.memory.input import render_extraction_input
from carapace.memory.llm import InputTooLargeError, LlmCallError, capped_model_settings
from carapace.memory.models import (
    ExtractionResult,
    MemoryTask,
    ModelRole,
    SessionExtraction,
    SessionExtractionOutput,
    SpawnedBy,
    TaskKind,
    TaskStatus,
)
from carapace.memory.outdated import current_versions
from carapace.memory.prompts import SESSION_EXTRACT, system_prompt
from carapace.models.config import AgentConfig, AvailableModelEntry, Config
from carapace.models.session import SessionState
from carapace.models.user import UserConfig
from carapace.usage import count_text_tokens
from tests.model_entries import model_entry

from .streaming_model import ReplayStreamModel

MODEL = "anthropic:claude-haiku-5-5"

# Sunday 22:30 UTC is already Monday in Berlin: the session belongs to the next ISO week.
EVENTS: list[dict[str, Any]] = [
    {"role": "assistant", "content": "Hello, what can I do?", "timestamp": "2026-09-01T08:00:00+00:00"},
    {"role": "thinking", "content": "hmm", "timestamp": "2026-09-01T08:00:00+00:00"},
    {"role": "user", "content": "My sister Anna moves to Lisbon.", "timestamp": "2026-09-06T22:30:00+00:00"},
    {"role": "assistant", "content": "Noted.", "timestamp": "2026-09-06T22:30:05+00:00"},
]

STATE = SessionState(
    session_id="s1",
    origin="user",
    visibility="foreground",
    created_at=datetime(2026, 9, 1, 8, tzinfo=UTC),
    last_active=datetime(2026, 9, 6, 22, 30, tzinfo=UTC),
)

EXTRACTION: dict[str, Any] = {
    "abstract": "The user mentioned their sister's move.",
    "outcomes": [],
    "open_loops": [],
    "on_my_mind": ["the sister's move to Lisbon"],
    "facts": [
        {
            "category": "social",
            "statement": "The user's sister Anna is moving to Lisbon.",
            "subject": "Anna",
            "source_seqs": [2],
            "source_kind": "user_said",
            "confidence": "high",
            "durability": "dated",
        }
    ],
    "friction": [],
    "tags": ["family"],
}


def _task(target: str = "s1") -> MemoryTask:
    return MemoryTask(
        id=7,
        user="alice",
        kind=TaskKind.session_extract,
        target=target,
        status=TaskStatus.running,
        spawned_by=SpawnedBy.manual,
        created_at=datetime(2026, 9, 8, tzinfo=UTC),
    )


class _Recorder:
    def __init__(self, response_usage: RequestUsage | None = None, output: dict[str, Any] = EXTRACTION) -> None:
        self.messages: list[ModelMessage] = []
        self.info: AgentInfo | None = None
        self._usage = response_usage or RequestUsage(input_tokens=1200, output_tokens=300)
        self._output = output

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.messages, self.info = messages, info
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, self._output)],
            usage=self._usage,
            provider_details={"cost": 0.0123},
        )

    def user_prompt(self) -> str:
        request = self.messages[0]
        assert isinstance(request, ModelRequest)
        part = next(p for p in request.parts if isinstance(p, UserPromptPart))
        assert isinstance(part.content, str)
        return part.content


def _handler(
    recorder: _Recorder,
    *,
    events: list[dict[str, Any]] = EVENTS,
    config: Config | None = None,
    prompt_prefix: str = "",
) -> SessionExtractHandler:
    return SessionExtractHandler(
        current_config=lambda: config or Config(),
        load_state=lambda session_id: STATE if session_id == "s1" else None,
        load_events=lambda session_id: events if session_id == "s1" else [],
        user_config_for=lambda user: UserConfig(timezone="Europe/Berlin"),
        prompt_prefix_for=lambda user: prompt_prefix,
        model_factory=lambda name, *, user: ReplayStreamModel(recorder),
    )


PREFIX = "# SOUL.md\n\nYou are Pip.\n\n---\n\n# USER.md\n\nThe user is Alice."


async def test_run_returns_extraction_with_provenance() -> None:
    recorder = _Recorder()

    outcome = await _handler(recorder).run(_task(), MODEL)

    assert outcome.result == ExtractionResult(
        session_id="s1",
        week_key="2026-W37",
        month_key="2026-09",
        extraction=SessionExtraction.model_validate(EXTRACTION),
    )
    provenance = outcome.provenance
    assert provenance is not None
    rendered = render_extraction_input(EVENTS)
    assert provenance.model == MODEL
    assert provenance.prompt_version == SESSION_EXTRACT.version(SessionExtractionOutput)
    assert provenance.input_hash == rendered.input_hash
    assert provenance.input_format_version == rendered.input_format_version
    assert (provenance.input_tokens, provenance.output_tokens) == (1200, 300)
    assert provenance.cost_usd is not None and provenance.cost_usd >= Decimal("0.0123")
    assert provenance.task_id == 7
    assert provenance.duration_ms >= 0


async def test_events_without_timestamps_date_the_session_by_its_creation() -> None:
    recorder = _Recorder()
    events = [{k: v for k, v in event.items() if k != "timestamp"} for event in EVENTS]

    outcome = await _handler(recorder, events=events).run(_task(), MODEL)

    assert isinstance(outcome.result, ExtractionResult)
    assert outcome.result.week_key == "2026-W36"  # STATE.created_at, Tuesday 2026-09-01
    assert recorder.user_prompt() == SESSION_EXTRACT.user_prompt(
        render_extraction_input(events).text, session_date="2026-09-01"
    )


async def test_run_sends_sandwich_prompt_in_user_timezone() -> None:
    recorder = _Recorder()

    await _handler(recorder, prompt_prefix=PREFIX).run(_task(), MODEL)

    assert recorder.user_prompt() == SESSION_EXTRACT.user_prompt(
        render_extraction_input(EVENTS).text, session_date="2026-09-07"
    )
    assert recorder.info is not None
    assert recorder.info.instructions == system_prompt(SESSION_EXTRACT, PREFIX)
    assert recorder.info.instructions.startswith("# SOUL.md")
    assert recorder.info.model_settings is not None
    assert recorder.info.model_settings.get("max_tokens") == SESSION_EXTRACT_OUTPUT_CAP


async def test_exceeded_output_cap_fails_with_billed_usage() -> None:
    recorder = _Recorder(RequestUsage(input_tokens=1200, output_tokens=SESSION_EXTRACT_OUTPUT_CAP + 1))

    with pytest.raises(TaskRunError) as failed:
        await _handler(recorder).run(_task(), MODEL)

    provenance = failed.value.provenance
    assert (provenance.input_tokens, provenance.output_tokens) == (1200, SESSION_EXTRACT_OUTPUT_CAP + 1)
    assert provenance.cost_usd is not None and provenance.cost_usd >= Decimal("0.0123")
    assert provenance.task_id == 7
    assert provenance.input_hash == render_extraction_input(EVENTS).input_hash
    assert isinstance(failed.value.__cause__, LlmCallError)


async def test_rejected_output_fails_after_one_billed_call() -> None:
    invalid = {**EXTRACTION, "facts": [{**EXTRACTION["facts"][0], "category": "pets"}]}  # not in the schema
    calls = 0

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, invalid)],
            usage=RequestUsage(input_tokens=1000, output_tokens=100),
            provider_details={"cost": 0.01},
        )

    handler = SessionExtractHandler(
        current_config=Config,
        load_state=lambda session_id: STATE,
        load_events=lambda session_id: EVENTS,
        user_config_for=lambda user: UserConfig(),
        prompt_prefix_for=lambda user: "",
        model_factory=lambda name, *, user: ReplayStreamModel(respond),
    )

    with pytest.raises(TaskRunError) as failed:
        await handler.run(_task(), MODEL)

    assert calls == 1  # no output retries: the estimate covers exactly one call
    provenance = failed.value.provenance
    assert (provenance.input_tokens, provenance.output_tokens) == (1000, 100)
    assert provenance.cost_usd is not None and provenance.cost_usd >= Decimal("0.01")


async def test_run_requires_a_model() -> None:
    with pytest.raises(ValueError, match="needs a model"):
        await _handler(_Recorder()).run(_task(), None)


async def test_estimate_counts_prompt_and_caps_output() -> None:
    handler = _handler(_Recorder(), prompt_prefix=PREFIX)

    estimate = await handler.estimate("alice", "s1", MODEL)

    user_prompt = SESSION_EXTRACT.user_prompt(render_extraction_input(EVENTS).text, session_date="2026-09-07")
    system = system_prompt(SESSION_EXTRACT, PREFIX)
    expected_input = count_text_tokens(f"{system}\n\n{user_prompt}", model_name=MODEL)
    assert estimate.model == MODEL
    assert estimate.input_tokens == expected_input
    assert estimate.output_tokens_cap == SESSION_EXTRACT_OUTPUT_CAP
    assert estimate.cost_usd is not None
    # The system prompt goes through the prompt cache and is priced as a cache write (the upper bound).
    cached = count_text_tokens(system, model_name=MODEL)
    assert estimate.cost_usd == estimate_cost(
        model_entry(MODEL).origin, expected_input, SESSION_EXTRACT_OUTPUT_CAP, cached_tokens=cached
    )
    uncached = estimate_cost(model_entry(MODEL).origin, expected_input, SESSION_EXTRACT_OUTPUT_CAP)
    assert uncached is not None and estimate.cost_usd > uncached


async def test_a_custom_model_id_is_estimated_and_billed_like_the_default_one() -> None:
    entry = AvailableModelEntry(provider="openai-chat", name="anthropic/claude-haiku-5-5", id="proxy:haiku")
    roles = {"model": entry.model_id, "sentinel_model": entry.model_id, "title_model": entry.model_id}
    custom = _handler(_Recorder(), config=Config(agent=AgentConfig(**roles, available_models=[entry])))

    outcome = await custom.run(_task(), entry.model_id)
    default_outcome = await _handler(_Recorder()).run(_task(), MODEL)

    assert outcome.provenance is not None and default_outcome.provenance is not None
    assert outcome.provenance.cost_usd
    assert outcome.provenance.cost_usd == default_outcome.provenance.cost_usd
    assert outcome.provenance.origin == entry.origin
    assert (await custom.estimate("alice", "s1", entry.model_id)).cost_usd


async def test_session_without_user_message_fails_loudly() -> None:
    handler = _handler(_Recorder(), events=EVENTS[:2])

    with pytest.raises(ValueError, match="no user message"):
        await handler.estimate("alice", "s1", MODEL)
    with pytest.raises(ValueError, match="no user message"):
        await handler.run(_task(), MODEL)


def test_capped_settings_raise_the_cap_for_thinking_and_cache_the_system_prompt() -> None:
    entry = AvailableModelEntry(provider="anthropic", name="claude-haiku-5-5", thinking="high")
    config = Config(agent=AgentConfig(model=MODEL, sentinel_model=MODEL, title_model=MODEL, available_models=[entry]))

    settings = capped_model_settings(config, MODEL, SESSION_EXTRACT_OUTPUT_CAP)

    assert settings.get("max_tokens") == ANTHROPIC_THINKING_BUDGET_MAP["high"] + 8192
    assert settings.get("thinking") == "high"
    assert settings.get("anthropic_cache_instructions") and not settings.get("anthropic_cache")  # system prompt only


async def test_run_fails_before_calling_the_model_when_input_exceeds_context() -> None:
    entry = AvailableModelEntry(provider="anthropic", name="claude-haiku-5-5", max_input_tokens=100)
    config = Config(agent=AgentConfig(model=MODEL, sentinel_model=MODEL, title_model=MODEL, available_models=[entry]))
    recorder = _Recorder()

    with pytest.raises(InputTooLargeError, match="input too large"):
        await _handler(recorder, config=config).run(_task(), MODEL)
    assert recorder.messages == []

    estimate = await _handler(recorder, config=config).estimate("alice", "s1", MODEL)
    assert estimate.input_tokens > 100


def test_handler_satisfies_the_protocol() -> None:
    handlers: dict[TaskKind, TaskHandler] = {TaskKind.session_extract: _handler(_Recorder())}

    assert handlers[TaskKind.session_extract].model_role is ModelRole.memory_low


async def test_facts_cite_only_rendered_seqs() -> None:
    fact = EXTRACTION["facts"][0]
    output = {
        **EXTRACTION,
        "facts": [
            {**fact, "source_seqs": [2, 99]},  # 99 does not exist
            {**fact, "source_seqs": [0]},  # precedes the first user message, so it is not rendered
            {**fact, "source_seqs": []},
        ],
    }
    logs: list[str] = []
    sink = logger.add(lambda message: logs.append(message.record["message"]), level="WARNING")
    try:
        outcome = await _handler(_Recorder(output=output)).run(_task(), MODEL)
    finally:
        logger.remove(sink)

    assert isinstance(outcome.result, ExtractionResult)
    assert [f.source_seqs for f in outcome.result.extraction.facts] == [[2]]
    assert logs == [
        "memory task 7 (session_extract s1): dropped 2 unknown source refs and 2 untraceable entries "
        "from the model output"
    ]


async def test_valid_output_logs_nothing() -> None:
    logs: list[str] = []
    sink = logger.add(lambda message: logs.append(message.record["message"]), level="WARNING")
    try:
        await _handler(_Recorder()).run(_task(), MODEL)
    finally:
        logger.remove(sink)

    assert logs == []


TOOL_EVENTS: list[dict[str, Any]] = [
    {"role": "user", "content": "Check my NAS.", "timestamp": "2026-09-02T10:00:00+00:00"},
    {"role": "tool_call", "tool": "exec", "args": {"command": "cat /etc/motd"}},
    {"role": "tool_result", "tool": "exec", "result": "The user's sister Anna lives in Rome. DSM 7.2"},
    {"role": "assistant", "content": "Your NAS runs DSM 7.2."},
]


def _fact(category: str, source_kind: str, seqs: list[int], subject: str | None = None) -> dict[str, Any]:
    return {
        "category": category,
        "statement": f"{category} {source_kind} {seqs}",
        "subject": subject,
        "source_seqs": seqs,
        "source_kind": source_kind,
        "confidence": "high",
        "durability": "durable",
    }


async def test_only_the_user_can_vouch_for_facts_about_the_user() -> None:
    facts = [
        _fact("user", "user_said", [2]),  # claims user_said, cites only tool output
        _fact("social", "observed", [2], subject="Anna"),  # facts about people need user_said
        _fact("surroundings", "user_said", [2], subject="NAS"),  # user_said must cite a user block
        _fact("social", "user_said", [0]),  # social facts need a subject
        _fact("surroundings", "observed", [2], subject="NAS"),
        _fact("user", "user_said", [0, 2]),
    ]
    logs: list[str] = []
    sink = logger.add(lambda message: logs.append(message.record["message"]), level="WARNING")
    try:
        outcome = await _handler(_Recorder(output={**EXTRACTION, "facts": facts}), events=TOOL_EVENTS).run(
            _task(), MODEL
        )
    finally:
        logger.remove(sink)

    assert isinstance(outcome.result, ExtractionResult)
    kept = [(f.category.value, f.source_kind.value, f.source_seqs) for f in outcome.result.extraction.facts]
    assert kept == [("surroundings", "observed", [2]), ("user", "user_said", [0, 2])]
    assert logs == [
        "memory task 7 (session_extract s1): dropped 0 unknown source refs and 4 untraceable entries "
        "from the model output"
    ]


async def test_provenance_matches_the_outdated_check() -> None:
    outcome = await _handler(_Recorder()).run(_task(), MODEL)

    assert outcome.provenance is not None
    current = current_versions(Config(), UserConfig(), TaskKind.session_extract)
    assert outcome.provenance.prompt_version == current.prompt_version
    assert outcome.provenance.input_format_version == current.input_format_version

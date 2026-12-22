"""SessionEngine slash command, usage, and budget-related tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from pydantic_ai.providers.openai_codex import CredentialsRefreshError
from pydantic_ai.usage import RunUsage

import carapace.usage as usage_mod
from carapace.builder.skill_builds import SkillBuilds
from carapace.codex_auth import CODEX_RECONNECT_MESSAGE, CodexNotConnectedError
from carapace.knowledge import KnowledgeRepoRegistry
from carapace.models.session import SessionBudget
from carapace.models.skills import SkillInfo
from carapace.session.usage_budget import parse_budget_limit
from carapace.usage import LlmRequestRecord, LlmRequestState, ModelUsage, UsageTracker
from carapace.ws_models import TurnMessage
from tests.model_entries import model_entry
from tests.session_helpers import (
    _FakeSubscriber,
    _make_engine,
    _patch_sentinel,
    _sandbox_refresh_snapshot_mock,
    _turn_finished,
    _without_timestamp,
)


def test_set_title_stores_it_for_an_active_session(tmp_path: Path, db_factory):
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)

        asyncio.run(engine.set_title(sid, "Hello world"))

        assert active.state.title == "Hello world"
        assert engine.session_mgr.load_state(sid).title == "Hello world"


def test_generate_session_title_titles_it_from_the_conversation(tmp_path: Path, db_factory):
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        engine.session_mgr.append_events(sid, [{"role": "user", "content": "talk about cats"}])

        with patch("carapace.session.engine.generate_title", new=AsyncMock(return_value="📌 Cats chat")):
            title = asyncio.run(engine.generate_session_title(sid))

        assert title == active.state.title == "📌 Cats chat"


def test_budget_limits_accept_k_and_m_suffixes():
    assert parse_budget_limit("input", "100k") == 100_000
    assert parse_budget_limit("output", "2M") == 2_000_000


def test_update_session_budget_broadcasts_limits_to_all_subscribers(tmp_path: Path, db_factory):
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        first, second = _FakeSubscriber(), _FakeSubscriber()
        engine.subscribe(sid, first)
        engine.subscribe(sid, second)

        asyncio.run(engine.update_session_budget(sid, {"tool_calls": 5}))

        for sub in (first, second):
            [(usage, budget)] = sub.status_updates
            assert budget == SessionBudget(tool_calls=5)
            assert usage is not None
            assert [gauge.key for gauge in usage.budget_gauges] == ["tool_calls"]


def test_a_fractional_tool_call_budget_is_invalid():
    with pytest.raises(ValueError, match=r"Invalid tool call budget: 1\.5"):
        parse_budget_limit("tool_calls", "1.5")


def test_update_session_budget_sets_and_clears_limits_in_one_write(tmp_path: Path, db_factory):
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies", budget=SessionBudget(input_tokens=500)).session_id
        sub = _FakeSubscriber()
        active = engine.subscribe(sid, sub)

        with patch.object(engine.session_mgr, "save_state", wraps=engine.session_mgr.save_state) as save_state:
            messages = asyncio.run(
                engine.update_session_budget(
                    sid, {"input": None, "output": 0, "cost": Decimal("2.50"), "tool_calls": 1}
                )
            )

        save_state.assert_called_once()
        assert messages == [
            "Cleared input token budget.",
            "Cleared output token budget.",
            "Set cost budget to $2.5000.",
            "Set tool call budget to 1 tool call.",
        ]
        expected = SessionBudget(cost_usd=Decimal("2.50"), tool_calls=1)
        assert active.state.budget == expected
        assert engine.session_mgr.load_state(sid).budget == expected
        [(usage, budget)] = sub.status_updates
        assert budget == expected
        assert usage is not None
        assert [gauge.key for gauge in usage.budget_gauges] == ["cost", "tool_calls"]


def test_update_session_budget_works_for_inactive_session(tmp_path: Path, db_factory):
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id

        asyncio.run(engine.update_session_budget(sid, {"output": 2_000_000}))

        assert sid not in engine._active
        assert engine.session_mgr.load_state(sid).budget == SessionBudget(output_tokens=2_000_000)


def test_usage_details_include_the_tool_call_total(tmp_path: Path, db_factory):
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        active.usage_tracker.record_tool_call()
        active.usage_tracker.record_tool_call()

        assert engine.usage_details(active).total_tool_calls == 2


def test_the_skill_catalog_is_frozen_per_session_until_compaction(tmp_path: Path, db_factory) -> None:
    current = [SkillInfo(name="alpha", description="First")]
    skill_builds = MagicMock(spec=SkillBuilds)
    skill_builds.refresh = AsyncMock()
    skill_builds.catalog = MagicMock(side_effect=lambda _repo_dir: list(current))

    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory, skill_builds=skill_builds)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)

        async def _run() -> None:
            await engine._ensure_skill_catalog(active)
            current.append(SkillInfo(name="beta", description="Pushed mid-session"))
            await engine._ensure_skill_catalog(active)

            assert [info.name for info in engine._skill_catalog_for_session(sid)] == ["alpha"]
            assert engine.session_mgr.load_state(sid).skill_catalog == [SkillInfo(name="alpha", description="First")]

            # Compaction drops the snapshot together with the memory block; the next turn takes it anew.
            active.state.skill_catalog = None
            await engine._ensure_skill_catalog(active)
            assert [info.name for info in engine._skill_catalog_for_session(sid)] == ["alpha", "beta"]

        asyncio.run(_run())


def test_image_support_is_frozen_per_session_and_model(tmp_path: Path, db_factory) -> None:
    def offer(*, first: bool, second: bool) -> None:
        engine._config.agent.available_models = [
            model_entry("openai:first", vision=first),
            model_entry("openai:second", vision=second),
        ]

    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        offer(first=True, second=True)
        assert engine._ensure_image_support(active, "openai:first") is True

        offer(first=False, second=False)
        # As after a restart: only the stored state is left.
        active.state = engine.session_mgr.load_state(sid)
        assert engine._ensure_image_support(active, "openai:first") is True
        assert engine._ensure_image_support(active, "openai:second") is False
        assert engine._ensure_image_support(active, "openai:first") is False


def test_the_skill_catalog_stays_owner_scoped_for_two_users(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        registry = KnowledgeRepoRegistry(tmp_path)
        catalogs = {
            registry.ensure_user_repo("thies").knowledge_dir: [SkillInfo(name="alpha", description="Owner skill")],
            registry.ensure_user_repo("ada").knowledge_dir: [SkillInfo(name="beta", description="Other skill")],
        }
        refreshed: list[Path] = []
        skill_builds = MagicMock(spec=SkillBuilds)
        skill_builds.refresh = AsyncMock(side_effect=lambda repo_dir: refreshed.append(repo_dir))
        skill_builds.catalog = MagicMock(
            side_effect=lambda repo_dir: catalogs[repo_dir] if repo_dir in refreshed else []
        )

        engine = None

        def knowledge_repo_for_session(session_id: str):
            assert engine is not None
            owner = engine.session_mgr.load_meta(session_id).user
            return registry.get_for_user(owner)

        engine = _make_engine(
            tmp_path,
            session_factory=db_factory,
            knowledge_repo_for_session=knowledge_repo_for_session,
            skill_builds=skill_builds,
        )
        thies_state = engine.session_mgr.create_session("user", user="thies")
        ada_state = engine.session_mgr.create_session("user", user="ada")
        thies_sid = thies_state.session_id
        ada_sid = ada_state.session_id
        thies = engine.get_or_activate(thies_sid)
        ada = engine.get_or_activate(ada_sid)

        async def _run() -> None:
            await engine._ensure_skill_catalog(thies)
            await engine._ensure_skill_catalog(ada)

            assert engine._skill_catalog_for_session(thies_sid) == [SkillInfo(name="alpha", description="Owner skill")]
            assert engine._skill_catalog_for_session(ada_sid) == [SkillInfo(name="beta", description="Other skill")]

        asyncio.run(_run())
        assert engine._knowledge_dir_for_session(thies_sid) != engine._knowledge_dir_for_session(ada_sid)


def test_turn_usage_payload_contains_budget_gauges_without_agent_usage(tmp_path: Path, db_factory):
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies", budget=SessionBudget(input_tokens=1_000))
        active = engine.get_or_activate(state.session_id)

        payload = engine._turn_usage_payload(active)

        assert payload is not None
        assert payload.budget_gauges[0].key == "input"
        assert payload.budget_gauges[0].current_value == "0 tokens"


def test_turn_usage_payload_includes_reasoning_metrics(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        active = engine.get_or_activate(state.session_id)
        started_at = datetime.now(tz=UTC)
        active.llm_request_log.records.append(
            LlmRequestRecord(
                ts=started_at + timedelta(seconds=5),
                source="agent",
                model_name="anthropic:claude-haiku-4-5",
                input_tokens=100,
                output_tokens=20,
                started_at=started_at,
                first_thinking_at=started_at + timedelta(seconds=1),
                last_thinking_at=started_at + timedelta(seconds=2),
                first_text_at=started_at + timedelta(seconds=3),
                completed_at=started_at + timedelta(seconds=5),
                reasoning_tokens=42,
            )
        )

        payload = engine._turn_usage_payload(active)

        assert payload is not None
        assert payload.ttft_ms == 3000
        assert payload.reasoning_duration_ms == 2000
        assert payload.total_duration_ms == 5000
        assert payload.reasoning_tokens == 42


def test_activate_clears_stale_llm_request_state(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        engine.session_mgr.save_llm_request_state(
            state.session_id,
            LlmRequestState(
                request_id="stale",
                source="agent",
                model_name="anthropic:claude-haiku-4-5",
                started_at=datetime.now(tz=UTC),
                phase="thinking",
            ),
        )

        active = engine.get_or_activate(state.session_id)

        assert active.llm_request_state is None
        assert engine.session_mgr.load_llm_request_state(state.session_id) is None


def test_llm_request_recording_persists_request_level_thinking_event(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        with _patch_sentinel():
            engine = _make_engine(tmp_path, session_factory=db_factory)
            state = engine.session_mgr.create_session("user", user="thies")
            active = engine.get_or_activate(state.session_id)
            started_at = datetime.now(tz=UTC)
            request_state = LlmRequestState(
                request_id="req-1",
                source="agent",
                model_name="anthropic:claude-haiku-4-5",
                started_at=started_at,
                phase="thinking",
                first_thinking_at=started_at,
            )
            record = LlmRequestRecord(
                ts=started_at + timedelta(seconds=2),
                request_id="req-1",
                source="agent",
                model_name="anthropic:claude-haiku-4-5",
                started_at=started_at,
                first_thinking_at=started_at,
                first_text_at=started_at + timedelta(seconds=1),
                completed_at=started_at + timedelta(seconds=2),
                reasoning_tokens=17,
            )

            with engine.llm_request_recording(active):
                observer = usage_mod._llm_request_sink.get()
                assert observer is not None
                await observer.on_request_started(request_state)
                active.llm_request_thinking["req-1"] = "first thought"
                await observer.on_request_completed(record)

            events = engine.session_mgr.load_events(state.session_id)
            assert "timestamp" in events[-1]
            assert _without_timestamp(events[-1]) == {
                "role": "thinking",
                "content": "first thought",
                "request_id": "req-1",
                "reasoning_duration_ms": 1000,
                "reasoning_tokens": 17,
            }

    asyncio.run(_run())


def test_llm_request_recording_persists_timing_for_tool_only_thinking_event(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        with _patch_sentinel():
            engine = _make_engine(tmp_path, session_factory=db_factory)
            state = engine.session_mgr.create_session("user", user="thies")
            active = engine.get_or_activate(state.session_id)
            started_at = datetime.now(tz=UTC)
            request_state = LlmRequestState(
                request_id="req-tool",
                source="agent",
                model_name="anthropic:claude-haiku-4-5",
                started_at=started_at,
                phase="thinking",
                first_thinking_at=started_at,
            )
            record = LlmRequestRecord(
                ts=started_at + timedelta(seconds=3),
                request_id="req-tool",
                source="agent",
                model_name="anthropic:claude-haiku-4-5",
                started_at=started_at,
                first_thinking_at=started_at,
                completed_at=started_at + timedelta(seconds=3),
                reasoning_tokens=9,
            )

            with engine.llm_request_recording(active):
                observer = usage_mod._llm_request_sink.get()
                assert observer is not None
                await observer.on_request_started(request_state)
                active.llm_request_thinking["req-tool"] = "tool-only thought"
                await observer.on_request_completed(record)

            events = engine.session_mgr.load_events(state.session_id)
            assert "timestamp" in events[-1]
            assert _without_timestamp(events[-1]) == {
                "role": "thinking",
                "content": "tool-only thought",
                "request_id": "req-tool",
                "reasoning_duration_ms": 3000,
                "reasoning_tokens": 9,
            }

    asyncio.run(_run())


def test_submit_message_budget_exhausted_broadcasts_error(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies", budget=SessionBudget(input_tokens=100))
        sid = state.session_id
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)
        active = engine.get_active(sid)
        assert active is not None
        active.usage_tracker.models["test-model"] = ModelUsage(input_tokens=120)

        with patch("carapace.session.engine.run_agent_turn", new=AsyncMock()) as mocked_turn:
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _turn_finished(engine, sid)

        mocked_turn.assert_not_awaited()
        assert any("Session budget reached" in err for err in sub.errors)

    with _patch_sentinel():
        asyncio.run(_run())


def _record_mixed_usage(tracker: UsageTracker) -> None:
    """Agent on a ChatGPT subscription, sentinel on a pay-per-token API."""
    tracker.record(
        model_entry("openai-codex:gpt-5.4"), "agent", RunUsage(input_tokens=100_000, output_tokens=10_000, requests=3)
    )
    tracker.record(
        model_entry("anthropic:claude-haiku-4-5"), "sentinel", RunUsage(input_tokens=20_000, output_tokens=1_000)
    )


def test_mixed_session_blocks_on_the_equivalent_cost_limit_only(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        budget = SessionBudget(cost_usd=Decimal("5.00"), equivalent_cost_usd=Decimal("0.10"))
        sid = engine.session_mgr.create_session("user", user="thies", budget=budget).session_id
        sub = _FakeSubscriber()
        active = engine.subscribe(sid, sub)
        _record_mixed_usage(active.usage_tracker)

        with patch("carapace.session.engine.run_agent_turn", new=AsyncMock()) as mocked_turn:
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _turn_finished(engine, sid)

        mocked_turn.assert_not_awaited()
        [error] = sub.errors
        assert error.startswith("Session budget reached: equivalent cost $")
        assert error.endswith("Raise the limit to continue: /budget equivalent_cost N")

    with _patch_sentinel():
        asyncio.run(_run())


def test_the_cost_limit_blocks_a_session_on_a_custom_model_id(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        budget = SessionBudget(cost_usd=Decimal("0.10"))
        sid = engine.session_mgr.create_session("user", user="thies", budget=budget).session_id
        sub = _FakeSubscriber()
        active = engine.subscribe(sid, sub)
        proxied = model_entry("openai-chat:gemini-3.5-flash", id="proxy:gemini-3.5-flash")
        active.usage_tracker.record(proxied, "agent", RunUsage(input_tokens=1_000_000, output_tokens=1_000))

        with patch("carapace.session.engine.run_agent_turn", new=AsyncMock()) as mocked_turn:
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _turn_finished(engine, sid)

        mocked_turn.assert_not_awaited()
        [error] = sub.errors
        assert error.startswith("Session budget reached: cost $")

    with _patch_sentinel():
        asyncio.run(_run())


def test_usage_and_budget_split_actual_and_equivalent_cost(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        _record_mixed_usage(active.usage_tracker)
        total = active.usage_tracker.total_cost()

        [message] = await engine.update_session_budget(sid, {"equivalent_cost": Decimal(20)})

        assert message == "Set equivalent cost budget to $20.0000."
        assert active.state.budget.equivalent_cost_usd == Decimal(20)
        data = engine.usage_details(active).model_dump(mode="json")
        assert data["total_cost"] == {"actual": str(total.actual), "equivalent": str(total.equivalent)}
        assert data["model_costs"]["openai-codex:gpt-5.4"]["subscription"] is True
        assert data["model_costs"]["anthropic:claude-haiku-4-5"]["subscription"] is False
        assert data["category_costs"]["agent"]["actual"] == "0"
        assert [gauge["key"] for gauge in data["budget_gauges"]] == ["equivalent_cost"]

    with _patch_sentinel():
        asyncio.run(_run())


def test_submit_message_without_chatgpt_connection_broadcasts_actionable_error(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)

        not_connected = AsyncMock(side_effect=CodexNotConnectedError("thies"))
        with patch("carapace.session.engine.run_agent_turn", new=not_connected):
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _turn_finished(engine, sid)

        assert sub.errors == [str(CodexNotConnectedError("thies"))]

    with _patch_sentinel():
        asyncio.run(_run())


def test_submit_message_with_revoked_chatgpt_grant_asks_to_reconnect(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)

        refresh_failed = AsyncMock(side_effect=CredentialsRefreshError("Token request failed: invalid_grant"))
        with patch("carapace.session.engine.run_agent_turn", new=refresh_failed):
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _turn_finished(engine, sid)

        assert sub.errors == [CODEX_RECONNECT_MESSAGE]
        assert engine.session_mgr.load_events(sid)[-1]["content"] == CODEX_RECONNECT_MESSAGE

    with _patch_sentinel():
        asyncio.run(_run())


def test_submit_message_tool_call_budget_exhausted_broadcasts_error(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies", budget=SessionBudget(tool_calls=1))
        sid = state.session_id
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)

        async def _fail_on_second_tool_call(
            _user_input: str,
            deps: Any,
            _message_history: list[Any],
            *_args: Any,
            **_kwargs: Any,
        ) -> tuple[list[Any], str, str, None]:
            callback = deps.tool_call_callback
            assert callback is not None
            callback("read", {"path": "README.md"}, "", None, None, None)
            callback("read", {"path": "README.md"}, "", None, None, None)
            return [], "done", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_fail_on_second_tool_call):
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _turn_finished(engine, sid)

        active = engine.get_active(sid)
        assert active is not None
        assert active.usage_tracker.tool_calls == 1
        assert any("Session budget reached: tool calls 1 tool call / 1 tool call" in err for err in sub.errors)

    with _patch_sentinel():
        asyncio.run(_run())


def test_submit_message_refreshes_sandbox_once_after_completed_turn(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)

        async def _complete_turn(*_args: Any, **_kwargs: Any) -> tuple[list[Any], str, str, None]:
            return [], "done", "thinking", None

        with patch("carapace.session.engine.run_agent_turn", new=_complete_turn):
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _turn_finished(engine, sid)

        _sandbox_refresh_snapshot_mock(engine).assert_awaited_once_with(sid, measure_usage=True)

    with _patch_sentinel():
        asyncio.run(_run())


def test_submit_message_refresh_failure_does_not_block_completed_turn(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id
        sub = _FakeSubscriber()
        engine.subscribe(sid, sub)

        async def _complete_turn(*_args: Any, **_kwargs: Any) -> tuple[list[Any], str, str, None]:
            return [], "done", "thinking", None

        _sandbox_refresh_snapshot_mock(engine).side_effect = RuntimeError("snapshot refresh failed")

        with patch("carapace.session.engine.run_agent_turn", new=_complete_turn):
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _turn_finished(engine, sid)

        assert sub.errors == []
        event = engine.session_mgr.load_events(sid)[-1]
        assert "timestamp" in event
        assert _without_timestamp(event) == {"role": "assistant", "content": "done", "turn_id": ANY}

    with _patch_sentinel():
        asyncio.run(_run())


def test_submit_message_persists_final_status_in_events(tmp_path: Path, db_factory):
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        state = engine.session_mgr.create_session("user", user="thies")
        sid = state.session_id

        async def _complete_turn(*_args: Any, **_kwargs: Any) -> tuple[list[Any], str, str, str]:
            return [], "done", "thinking", "success"

        with patch("carapace.session.engine.run_agent_turn", new=_complete_turn):
            await engine.send_message(sid, TurnMessage(content="hello"))
            await _turn_finished(engine, sid)

        event = engine.session_mgr.load_events(sid)[-1]
        assert event["role"] == "assistant"
        assert event["content"] == "done"
        assert event["final_status"] == "success"

    with _patch_sentinel():
        asyncio.run(_run())

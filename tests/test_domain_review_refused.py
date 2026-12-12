"""A proxy domain review that the session's budget or a usage limit stops before the sentinel decides."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic_ai.exceptions import UsageLimitExceeded

from carapace.models.session import SessionBudget
from carapace.sandbox.manager import SandboxManager
from carapace.security.context import BoundaryEvaluation, SentinelVerdict
from carapace.session.engine import SessionEngine
from carapace.session.types import ActiveSession
from carapace.usage import SessionBudgetExceededError, UsageTracker, usage_budget_gauges
from tests.runtime_mocks import make_runtime_mock
from tests.session_helpers import _drain_background_tasks, _make_engine, _patch_sentinel
from tests.test_sandbox_manager import _sandbox_manager

_BUDGET_REACHED = SessionBudgetExceededError(
    usage_budget_gauges(UsageTracker(tool_calls=2), SessionBudget(tool_calls=2))
)


class _Session:
    """An attended session with a real sandbox manager in the middle of an exec; *review* is its sentinel's."""

    def __init__(self, engine: SessionEngine, manager: SandboxManager, active: ActiveSession) -> None:
        self.engine = engine
        self.manager = manager
        self.active = active
        self.session_id = active.state.session_id
        assert active.security is not None and active.sentinel is not None
        self.security = active.security
        self.security.sentinel_domain_batch_window_ms = 0
        self.review = AsyncMock()
        active.sentinel.evaluate_domain_access = self.review
        manager._exec_coordinator._grant_exec_scope(self.session_id, "curl https://a.example", tool_call_id=None)

    async def ask_for(self, *domains: str) -> list[BoundaryEvaluation]:
        """Requests of the running exec that reach the proxy together, so they are reviewed as one batch."""

        async def request(domain: str) -> BoundaryEvaluation:
            with self.engine.attach_sandbox_call(self.session_id):
                return await self.manager.request_domain_approval(self.session_id, domain)

        return list(await asyncio.gather(*(request(domain) for domain in domains)))

    async def rows(self) -> list[tuple[Any, ...]]:
        await _drain_background_tasks(self.active)
        return [
            (event["args"]["domain"], event["approval_verdict"], event["detail"])
            for event in self.engine.session_mgr.load_events(self.session_id)
            if event.get("tool") == "proxy_domain"
        ]

    def audit(self) -> list[tuple[Any, ...]]:
        return [
            (entry["domain"], entry["final_decision"], entry["explanation"])
            for entry in self.engine.session_mgr.load_audit(self.session_id)
            if entry["kind"] == "proxy_domain"
        ]


@pytest.fixture
def session(tmp_path: Path, db_factory: Any) -> _Session:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    manager = _sandbox_manager(
        runtime=make_runtime_mock(), data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory
    )
    engine._sandbox_mgr = manager
    session_id = engine.session_mgr.create_session("user", user="thies").session_id
    return _Session(engine, manager, engine.get_or_activate(session_id))


async def test_a_domain_review_the_budget_refuses_is_recorded_for_every_domain_of_the_batch(session: _Session) -> None:
    session.review.side_effect = _BUDGET_REACHED
    refusal = str(_BUDGET_REACHED)

    evaluations = await session.ask_for("a.example", "b.example")

    assert [(evaluation.allowed, evaluation.rejection) for evaluation in evaluations] == [(False, refusal)] * 2
    session.review.assert_awaited_once()
    assert await session.rows() == [
        ("a.example", "deny", f"[not reviewed] {refusal}"),
        ("b.example", "deny", f"[not reviewed] {refusal}"),
    ]
    assert session.audit() == [("a.example", "denied", refusal), ("b.example", "denied", refusal)]
    assert session.active.rows_under_review == {}


async def test_a_refused_domain_review_leaves_the_next_request_its_own_review(session: _Session) -> None:
    session.review.side_effect = [_BUDGET_REACHED, SentinelVerdict(decision="allow", explanation="fits")]

    [refused] = await session.ask_for("a.example")
    [allowed] = await session.ask_for("a.example")

    assert (refused.allowed, allowed.allowed) == (False, True)
    assert [(verdict, detail.split("]")[0]) for _domain, verdict, detail in await session.rows()] == [
        ("deny", "[not reviewed"),
        ("allow", "[sentinel: allow"),
    ]


async def test_a_domain_review_a_usage_limit_cuts_short_goes_to_the_user(session: _Session) -> None:
    session.review.side_effect = UsageLimitExceeded("Request limit reached.")
    escalated: list[str] = []

    async def ask_the_user(_session_id: str, subject: str, _context: dict[str, Any]) -> None:
        escalated.append(subject)

    session.security.set_user_escalation_callback(ask_the_user)

    [evaluation] = await session.ask_for("a.example")

    assert escalated == ["a.example"]
    assert evaluation.allowed is False
    [(_domain, verdict, detail)] = await session.rows()
    assert (verdict, session.active.rows_under_review) == ("deny", {})
    assert not detail.startswith("[sentinel] reviewing")
    assert [(domain, decision) for domain, decision, _explanation in session.audit()] == [("a.example", "denied")]

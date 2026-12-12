"""Every credential review of an exec leaves its outcome: a finished row, an action log entry, an audit entry."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai.exceptions import UsageLimitExceeded

from carapace.models.credentials import CredentialMetadata
from carapace.security import evaluate_credential_with, evaluate_upfront_request_with
from carapace.security.context import CredentialAccessEntry, SentinelVerdict, SessionSecurity, UpfrontRequest
from carapace.security.sentinel import Sentinel
from carapace.session.engine import SessionEngine
from tests.runtime_mocks import make_runtime_mock
from tests.session_helpers import _drain_background_tasks, _make_engine, _patch_sentinel
from tests.test_sandbox_manager import _sandbox_manager

_REFUSAL = UsageLimitExceeded("Request limit reached.")


@pytest.fixture
def exec_session(tmp_path: Path, db_factory: Any) -> tuple[SessionEngine, str, SessionSecurity, MagicMock]:
    """A session with a real sandbox manager in the middle of an exec, and its sentinel to script."""
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    manager = _sandbox_manager(
        runtime=make_runtime_mock(), data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory
    )
    engine._sandbox_mgr = manager
    session_id = engine.session_mgr.create_session("user", user="thies").session_id
    active = engine.get_or_activate(session_id)
    manager._exec_coordinator._grant_exec_scope(session_id, "./sync.sh", tool_call_id=None)
    assert active.security is not None
    sentinel = MagicMock(spec=Sentinel)
    return engine, session_id, active.security, sentinel


async def _records(engine: SessionEngine, session_id: str, tool: str = "credential_access") -> dict[str, list[Any]]:
    active = engine.get_or_activate(session_id)
    await _drain_background_tasks(active)
    assert active.security is not None
    kind = "proxy_domain" if tool == "proxy_domain" else "credential_access"
    return {
        "rows": [
            (event["approval_verdict"], event["detail"])
            for event in engine.session_mgr.load_events(session_id)
            if event.get("tool") == tool
        ],
        "action_log": [
            entry.decision for entry in active.security.action_log if isinstance(entry, CredentialAccessEntry)
        ],
        "audit": [
            entry["final_decision"] for entry in engine.session_mgr.load_audit(session_id) if entry["kind"] == kind
        ],
    }


async def _get_credential(security: SessionSecurity, sentinel: MagicMock) -> bool:
    evaluation = await evaluate_credential_with(
        security, sentinel, "bw/id-1", "Example", "", "`ccred get` (password)", "./sync.sh", follow_up=False
    )
    return evaluation.allowed


async def test_a_credential_denied_and_retried_in_one_exec_leaves_both_outcomes(exec_session: Any) -> None:
    engine, session_id, security, sentinel = exec_session
    sentinel.evaluate_credential_access = AsyncMock(
        side_effect=[
            SentinelVerdict(decision="deny", explanation="Say what it is for."),
            SentinelVerdict(decision="allow", explanation="fits"),
        ]
    )

    assert await _get_credential(security, sentinel) is False
    assert await _get_credential(security, sentinel) is True

    assert await _records(engine, session_id) == {
        # Each review finished its own row: none is left on "reviewing".
        "rows": [("deny", "[sentinel: deny] Say what it is for."), ("allow", "[sentinel: allow] fits")],
        "action_log": ["denied", "approved"],
        "audit": ["denied", "allowed"],
    }


async def test_a_credential_review_a_usage_limit_refuses_is_recorded_as_denied(exec_session: Any) -> None:
    engine, session_id, security, sentinel = exec_session
    sentinel.evaluate_credential_access = AsyncMock(side_effect=_REFUSAL)

    with pytest.raises(UsageLimitExceeded):
        await _get_credential(security, sentinel)

    assert await _records(engine, session_id) == {
        "rows": [("deny", f"[not reviewed] {_REFUSAL}")],
        "action_log": ["denied"],
        "audit": ["denied"],
    }


async def test_an_upfront_review_a_usage_limit_refuses_is_recorded_as_denied(exec_session: Any) -> None:
    engine, session_id, security, sentinel = exec_session
    sentinel.evaluate_upfront_request = AsyncMock(side_effect=_REFUSAL)
    request = UpfrontRequest(
        domains=["api.example.com"],
        credentials=[CredentialMetadata(vault_path="bw/id-1", name="Example")],
        access_tokens=[],
        tunnels=[],
        store_path=None,
    )

    with pytest.raises(UsageLimitExceeded):
        await evaluate_upfront_request_with(security, sentinel, request, "./sync.sh", follow_up=False)

    assert await _records(engine, session_id) == {
        "rows": [("deny", f"[not reviewed] {_REFUSAL}")],
        "action_log": ["denied"],
        "audit": ["denied"],
    }
    domain = await _records(engine, session_id, "proxy_domain")
    assert (domain["rows"], domain["audit"]) == ([("deny", f"[not reviewed] {_REFUSAL}")], ["denied"])

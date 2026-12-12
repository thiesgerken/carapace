"""A boundary review's outcome finishes the row of that review, also when its exec has ended and another runs."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai.exceptions import UsageLimitExceeded

from carapace.models.credentials import CredentialMetadata
from carapace.sandbox.manager import SandboxManager
from carapace.sandbox.proxy import ProxyServer
from carapace.security import evaluate_credential_with, evaluate_push_with, evaluate_upfront_request_with
from carapace.security.context import SentinelVerdict, SessionSecurity, UpfrontRequest
from carapace.security.sentinel import Sentinel
from carapace.session.engine import SessionEngine
from carapace.session.types import ActiveSession, RunningToolCall
from tests.pushed_change import pushed_change
from tests.runtime_mocks import make_runtime_mock
from tests.session_helpers import _drain_background_tasks, _make_engine, _patch_sentinel, _until
from tests.test_sandbox_manager import _sandbox_manager


@dataclass
class _Session:
    engine: SessionEngine
    manager: SandboxManager
    session_id: str
    active: ActiveSession
    security: SessionSecurity

    def start_exec(self, tool_call_id: str, tool_id: str) -> None:
        """An exec that the agent's tool call *tool_call_id* runs; its card is *tool_id*."""
        self.active.running_tool_calls[tool_call_id] = RunningToolCall(tool_id=tool_id, started=time.monotonic())
        self.manager._exec_coordinator._grant_exec_scope(self.session_id, "./sync.sh", tool_call_id=tool_call_id)

    async def end_exec(self) -> None:
        coordinator = self.manager._exec_coordinator
        coordinator._revoke_exec_scope(self.session_id)
        await coordinator._state.exec_end_cbs[self.session_id](False)

    def ask(self, review: Any) -> asyncio.Task[Any]:
        """A request from inside the sandbox, as the sandbox API takes it: attached to the exec that runs now."""

        async def request() -> Any:
            with self.engine.attach_sandbox_call(self.session_id):
                return await review()

        return asyncio.create_task(request())

    async def rows(self, tool: str) -> list[tuple[Any, ...]]:
        await _drain_background_tasks(self.active)
        return [
            (event.get("parent_tool_id"), event["approval_verdict"], event["detail"])
            for event in self.engine.session_mgr.load_events(self.session_id)
            if event.get("tool") == tool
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
    active = engine.get_or_activate(session_id)
    assert active.security is not None
    return _Session(engine, manager, session_id, active, active.security)


def _held_verdicts(*verdicts: SentinelVerdict) -> tuple[AsyncMock, list[asyncio.Event]]:
    """A sentinel review that answers its n-th call with the n-th verdict once the n-th event is set."""
    releases = [asyncio.Event() for _ in verdicts]
    calls = iter(zip(releases, verdicts, strict=True))

    async def review(*_args: object, **_kwargs: object) -> SentinelVerdict:
        release, verdict = next(calls)
        await release.wait()
        return verdict

    return AsyncMock(side_effect=review), releases


_ALLOW = SentinelVerdict(decision="allow", explanation="fits")
_DENY = SentinelVerdict(decision="deny", explanation="Not again.")
_EXEC_ENDED = "[exec ended] The command ended before a decision was made. The sentinel's verdict was allow: fits"


async def _two_execs_ask(
    session: _Session, review: AsyncMock, releases: list[asyncio.Event], request: Any, *, second_exec_ends: bool
) -> None:
    """Exec A asks and ends during the review; exec B asks for the same; A's verdict comes first, then B's."""
    first, second = releases
    session.start_exec("call-a", "tool-a")
    asked_by_a = session.ask(request)
    await _until(lambda: review.await_count == 1)
    await session.end_exec()
    session.start_exec("call-b", "tool-b")
    asked_by_b = session.ask(request)
    await _until(lambda: review.await_count == 2)
    if second_exec_ends:
        await session.end_exec()

    first.set()
    await asked_by_a
    second.set()
    await asked_by_b


@pytest.mark.parametrize("second_exec_ends", [False, True])
async def test_a_late_credential_verdict_finishes_its_own_row_not_the_next_execs(
    session: _Session, second_exec_ends: bool
) -> None:
    sentinel = MagicMock(spec=Sentinel)
    sentinel.evaluate_credential_access, releases = _held_verdicts(_ALLOW, _DENY)

    def get_credential() -> Any:
        return evaluate_credential_with(
            session.security, sentinel, "bw/id-1", "Example", "", "`ccred get` (password)", "./sync.sh", follow_up=False
        )

    await _two_execs_ask(
        session, sentinel.evaluate_credential_access, releases, get_credential, second_exec_ends=second_exec_ends
    )

    second = "[exec ended] The command ended before a decision was made. The sentinel's verdict was deny: Not again."
    assert await session.rows("credential_access") == [
        ("tool-a", "deny", _EXEC_ENDED),
        ("tool-b", "deny", second if second_exec_ends else "[sentinel: deny] Not again."),
    ]
    # The audit log keeps what the sentinel said next to what came of the request.
    late, _in_time = [
        entry
        for entry in session.engine.session_mgr.load_audit(session.session_id)
        if entry["kind"] == "credential_access"
    ]
    assert (late["sentinel_verdict"]["decision"], late["final_decision"]) == ("allow", "denied")
    assert late["explanation"] == _EXEC_ENDED.removeprefix("[exec ended] ")


async def test_a_late_upfront_verdict_finishes_its_own_rows(session: _Session) -> None:
    sentinel = MagicMock(spec=Sentinel)
    sentinel.evaluate_upfront_request, releases = _held_verdicts(_ALLOW, _DENY)
    declared = UpfrontRequest(
        domains=["api.example.com"],
        credentials=[CredentialMetadata(vault_path="bw/id-1", name="Example")],
        access_tokens=[],
        tunnels=[],
        store_path=None,
    )

    def cgate_request() -> Any:
        return evaluate_upfront_request_with(session.security, sentinel, declared, "./sync.sh", follow_up=False)

    await _two_execs_ask(session, sentinel.evaluate_upfront_request, releases, cgate_request, second_exec_ends=False)

    expected = [("tool-a", "deny", _EXEC_ENDED), ("tool-b", "deny", "[sentinel: deny] Not again.")]
    assert await session.rows("credential_access") == expected
    assert await session.rows("proxy_domain") == expected


async def test_a_late_push_verdict_finishes_its_own_row(session: _Session) -> None:
    sentinel = MagicMock(spec=Sentinel)
    sentinel.evaluate_push, releases = _held_verdicts(_ALLOW, _DENY)

    def push() -> Any:
        return evaluate_push_with(
            session.security,
            sentinel,
            "refs/heads/main",
            True,
            pushed_change("notes.md"),
            shared_artifacts=set(),
            flake_input_changes=[],
        )

    await _two_execs_ask(session, sentinel.evaluate_push, releases, push, second_exec_ends=False)

    # A push is decided by its commits, whatever exec ran it: the late verdict stands.
    assert await session.rows("git_push") == [
        ("tool-a", "allow", "[sentinel: allow] fits"),
        ("tool-b", "deny", "[sentinel: deny] Not again."),
    ]


async def test_a_late_verdict_keeps_its_rows_parent_when_the_next_exec_reuses_the_call_id(session: _Session) -> None:
    sentinel = MagicMock(spec=Sentinel)
    sentinel.evaluate_credential_access, (first, second) = _held_verdicts(_ALLOW, _DENY)

    def get_credential() -> Any:
        return evaluate_credential_with(
            session.security, sentinel, "bw/id-1", "Example", "", "`ccred get` (password)", "./sync.sh", follow_up=False
        )

    # Some providers number their calls per response, so two execs can run under the same call id.
    session.start_exec("call_0", "tool-a")
    asked_by_a = session.ask(get_credential)
    await _until(lambda: sentinel.evaluate_credential_access.await_count == 1)
    await session.end_exec()
    session.start_exec("call_0", "tool-b")
    asked_by_b = session.ask(get_credential)
    await _until(lambda: sentinel.evaluate_credential_access.await_count == 2)
    first.set()
    await asked_by_a
    second.set()
    await asked_by_b

    assert [parent for parent, _verdict, _detail in await session.rows("credential_access")] == ["tool-a", "tool-b"]


async def test_a_push_review_a_usage_limit_refuses_finishes_its_row(session: _Session) -> None:
    refusal = UsageLimitExceeded("Request limit reached.")
    sentinel = MagicMock(spec=Sentinel)
    sentinel.evaluate_push = AsyncMock(side_effect=[refusal, _ALLOW])

    def push() -> Any:
        return evaluate_push_with(
            session.security,
            sentinel,
            "refs/heads/main",
            True,
            pushed_change("notes.md"),
            shared_artifacts=set(),
            flake_input_changes=[],
        )

    # From the UI's push button: no exec runs.
    with pytest.raises(UsageLimitExceeded):
        await session.ask(push)
    await session.ask(push)

    # The second push opens its own row instead of writing into the refused one.
    assert await session.rows("git_push") == [
        (None, "deny", f"[not reviewed] {refusal}"),
        (None, "allow", "[sentinel: allow] fits"),
    ]


class _Client:
    """The sandbox's end of a proxy connection: only what the proxy answers matters here."""

    def write(self, _data: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass


async def test_a_destination_the_proxy_refuses_is_a_row_of_the_exec_that_asked(session: _Session) -> None:
    proxy = ProxyServer(
        verify_session_token=lambda _sid, _token: True,
        verify_pre_session_token=lambda _sid, _token: False,
        get_allowed_domains=lambda _sid: set(),
        attach_sandbox_call=session.engine.attach_sandbox_call,
        notify_domain_access=session.manager.notify_domain_access,
    )
    session.start_exec("call-a", "tool-a")

    addresses = await proxy._checked_addresses(_Client(), session.session_id, "10.0.0.5", 443)  # type: ignore[arg-type]

    assert addresses is None
    [(parent, verdict, _detail)] = await session.rows("proxy_domain")
    assert (parent, verdict) == ("tool-a", "deny")

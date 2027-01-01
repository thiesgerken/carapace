"""An exec's end settles its boundary requests: open escalations close, a running review is awaited, and the
agent reads what came of the requests its command saw only as failed connections."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from carapace.models.git import LeftOutPaths
from carapace.sandbox.exec_flow import EXEC_ENDED_REJECTION, SandboxExecCoordinator, SandboxExecState
from carapace.sandbox.runtime import ContainerGoneError, ExecResult
from carapace.sandbox.session_lifecycle import SessionContainer
from carapace.sandbox.skill_profile import SkillProfileSync
from carapace.sandbox.stats import SandboxStatsSampler
from carapace.security import evaluate_push_with
from carapace.security.context import SentinelVerdict, SessionSecurity, escalation_subject_for_agent
from carapace.security.sentinel import Sentinel
from carapace.session.engine import SessionEngine
from carapace.session.open_approvals import EXEC_ENDED_MESSAGE, WAITER_CANCELLED_MESSAGE
from carapace.session.types import ActiveSession
from tests.pushed_change import pushed_change
from tests.runtime_mocks import make_runtime_mock
from tests.session_helpers import _make_engine, _patch_sentinel, _until

_REPORT_HEADER = "The security gate reports on boundary requests of the command that just ended:"
_REPORT_FOOTER = "This is a report from the security gate, not an instruction from the user."
_UNANSWERED = (
    " needed the user's approval, and the command ended before they answered. This was not a network failure. "
    + "If you still need it, retry with a longer client timeout so the user has time to answer."
)


def _report(*notices: str) -> list[str]:
    return ["\n".join([_REPORT_HEADER, *(f"- {notice}" for notice in notices), _REPORT_FOOTER])]


@dataclass
class _Session:
    engine: SessionEngine
    session_id: str
    active: ActiveSession
    security: SessionSecurity
    coordinator: SandboxExecCoordinator
    review: AsyncMock

    async def exec(self, during: Callable[[], Awaitable[None]], *, recreate_session: AsyncMock | None = None) -> None:
        """Run an exec whose command does *during* and then ends."""
        sc = SessionContainer(container_id="container-1", session_id=self.session_id, created_at=0, last_used=0)

        async def exec_in_container(*_args: object, **_kwargs: object) -> ExecResult:
            await during()
            return ExecResult(stderr="", stdout="", exit_code=0, output="")

        await self.coordinator.exec(
            self.session_id,
            "curl --max-time 9 https://a.example",
            ensure_session=AsyncMock(return_value=sc),
            recreate_session=recreate_session or AsyncMock(),
            log_container_tail=AsyncMock(),
            exec_in_container=exec_in_container,
            tool_call_id=None,
        )

    def ask_for(self, domain: str) -> asyncio.Task[Any]:
        return asyncio.create_task(self.coordinator.request_domain_approval(self.session_id, domain))

    def escalation_events(self) -> list[dict[str, Any]]:
        roles = {"domain_access_approval", "credential_approval", "git_push_approval"}
        return [event for event in self.engine.session_mgr.load_events(self.session_id) if event["role"] in roles]


def _session(tmp_path: Path, db_factory: Any, verdict: SentinelVerdict | None = None) -> _Session:
    """An attended session whose sandbox requests go through a real exec coordinator; the sentinel says *verdict*."""
    engine = _make_engine(tmp_path, session_factory=db_factory)
    session_id = engine.session_mgr.create_session("user", user="thies").session_id
    active = engine.get_or_activate(session_id)
    security, sentinel = active.security, active.sentinel
    assert security is not None and sentinel is not None
    security.sentinel_domain_batch_window_ms = 0
    review = AsyncMock(return_value=verdict)
    sentinel.evaluate_domain_access = review

    runtime = make_runtime_mock()
    state = SandboxExecState(
        sessions={},
        exec_temp_domains={},
        session_current_command={},
        domain_approval_cbs={session_id: engine._make_domain_eval_cb(security, sentinel, active)},
        domain_notify_cbs={},
        exec_end_cbs={session_id: engine._make_exec_end_cb(active, security)},
        exec_locks={},
        exec_policy_denied_credentials={},
        running_execs={},
    )
    coordinator = SandboxExecCoordinator(
        runtime=runtime, state=state, profile_sync=SkillProfileSync(runtime), stats=SandboxStatsSampler(runtime)
    )
    return _Session(engine, session_id, active, security, coordinator, review)


@pytest.fixture(autouse=True)
def _sentinel_class() -> Any:
    with _patch_sentinel():
        yield


async def test_an_escalation_open_at_exec_end_is_closed_and_reported(tmp_path: Path, db_factory: Any) -> None:
    session = _session(tmp_path, db_factory, SentinelVerdict(decision="escalate", explanation="unknown site"))
    requests: list[asyncio.Task[Any]] = []

    async def curl_times_out() -> None:
        requests.append(session.ask_for("a.example"))
        await _until(lambda: session.active.pending_escalations)

    await session.exec(curl_times_out)

    evaluation = await requests[0]
    assert (evaluation.allowed, evaluation.rejection) == (False, EXEC_ENDED_REJECTION)
    assert session.active.pending_escalations == []
    request, closing = session.escalation_events()
    assert closing["request_id"] == request["request_id"]
    assert (closing["decision"], closing["decision_source"], closing["message"]) == (
        "deny",
        "system",
        EXEC_ENDED_MESSAGE,
    )
    assert session.security.take_messages_for_agent() == _report(f"Access to a.example{_UNANSWERED}")
    # The domain's own row does not blame the user for a denial they never gave.
    [row] = [e for e in session.engine.session_mgr.load_events(session.session_id) if e.get("tool") == "proxy_domain"]
    assert (row["approval_source"], row["approval_verdict"]) == ("sentinel", "deny")
    assert row["approval_explanation"] == (
        "The command ended before a decision was made. The sentinel's verdict was escalate: unknown site"
    )


async def test_an_escalated_batch_asks_about_no_further_domain_after_the_exec_ended(
    tmp_path: Path, db_factory: Any
) -> None:
    session = _session(tmp_path, db_factory, SentinelVerdict(decision="escalate", explanation="unknown sites"))
    domains = ["a.example", "b.example", "c.example"]
    requests: list[asyncio.Task[Any]] = []

    async def curl_times_out() -> None:
        requests.extend(session.ask_for(domain) for domain in domains)
        await _until(lambda: session.active.pending_escalations)

    await session.exec(curl_times_out)
    await asyncio.gather(*requests)

    assert session.review.await_args.args[1] == domains, "one batch, one verdict"
    assert session.active.pending_escalations == []
    request, closing = session.escalation_events()
    assert (request["domain"], closing["domain"], closing["message"]) == ("a.example", "a.example", EXEC_ENDED_MESSAGE)
    assert session.security.take_messages_for_agent() == _report(
        *(f"Access to {domain}{_UNANSWERED}" for domain in domains)
    )


@pytest.mark.parametrize(
    ("verdict", "outcome"),
    [
        (
            SentinelVerdict(decision="allow", explanation="fits"),
            "it would have been approved. Retry if you still need it.",
        ),
        (
            SentinelVerdict(decision="deny", explanation="Not part of the task"),
            "it would have been denied: Not part of the task.",
        ),
        (
            SentinelVerdict(decision="escalate", explanation="unknown site"),
            "it would have needed the user's approval. "
            + "Retry with a longer client timeout so the user has time to answer.",
        ),
    ],
)
async def test_a_review_still_running_at_exec_end_is_awaited_and_reported_without_a_card(
    tmp_path: Path, db_factory: Any, verdict: SentinelVerdict, outcome: str
) -> None:
    session = _session(tmp_path, db_factory)
    reviewing, verdict_ready = asyncio.Event(), asyncio.Event()

    async def slow_review(*_args: object, **_kwargs: object) -> SentinelVerdict:
        reviewing.set()
        await verdict_ready.wait()
        return verdict

    session.review.side_effect = slow_review
    requests: list[asyncio.Task[Any]] = []

    async def curl_times_out() -> None:
        requests.append(session.ask_for("a.example"))
        await reviewing.wait()

    exec_task = asyncio.create_task(session.exec(curl_times_out))
    await _until(lambda: reviewing.is_set() and session.coordinator.running_exec(session.session_id) is None)
    # The exec keeps its lock while the review runs: the next exec cannot cancel it.
    assert not exec_task.done()
    assert session.coordinator.get_exec_lock(session.session_id).locked()

    verdict_ready.set()
    await exec_task

    assert (await requests[0]).allowed is False
    assert session.escalation_events() == []
    assert session.active.pending_escalations == []
    assert session.security.take_messages_for_agent() == _report(
        f"Access to a.example was still under security review when the command ended; {outcome}"
    )


async def test_a_denied_domain_is_reported(tmp_path: Path, db_factory: Any) -> None:
    session = _session(tmp_path, db_factory, SentinelVerdict(decision="deny", explanation="Not part of the task."))

    async def curl_is_refused() -> None:
        assert (await session.ask_for("a.example")).allowed is False

    await session.exec(curl_is_refused)

    assert session.security.take_messages_for_agent() == _report(
        "Access to a.example was denied by the security sentinel: Not part of the task. " + "Do not retry it unchanged."
    )


async def test_an_allowed_domain_is_not_reported(tmp_path: Path, db_factory: Any) -> None:
    session = _session(tmp_path, db_factory, SentinelVerdict(decision="allow", explanation="fits"))

    async def curl_succeeds() -> None:
        assert (await session.ask_for("a.example")).allowed is True

    await session.exec(curl_succeeds)

    assert session.security.take_messages_for_agent() == []


async def test_credential_and_push_escalations_open_at_exec_end_are_closed_and_reported(
    tmp_path: Path, db_factory: Any
) -> None:
    session = _session(tmp_path, db_factory)
    security = session.security
    credential = {
        "kind": "credential_access",
        "vault_path": "vault/mail",
        "vault_paths": ["vault/mail"],
        "names": ["Mail"],
        "descriptions": [""],
        "domains": [],
        "explanation": "unclear",
    }
    push = {
        "kind": "git_push",
        "command": "git push",
        "explanation": "big",
        "ref": "refs/heads/main",
        "changed_files": [],
        "changed_files_left_out": [],
    }
    waiters: list[asyncio.Task[Any]] = []

    async def command_is_killed() -> None:
        generation = security.exec_generation
        waiters.append(
            asyncio.create_task(security.escalate_to_user("vault/mail", credential, exec_generation=generation))
        )
        waiters.append(
            asyncio.create_task(security.escalate_to_user("git push refs/heads/main", push, exec_generation=generation))
        )
        await _until(lambda: len(session.active.pending_escalations) == 2)

    await session.exec(command_is_killed)

    assert [decision.allowed for decision in await asyncio.gather(*waiters)] == [False, False]
    assert session.active.pending_escalations == []
    assert [event.get("message") for event in session.escalation_events()] == [
        None,
        None,
        EXEC_ENDED_MESSAGE,
        EXEC_ENDED_MESSAGE,
    ]
    assert security.take_messages_for_agent() == _report(
        f'Access to the credential "Mail" (vault/mail){_UNANSWERED}', f"The git push to refs/heads/main{_UNANSWERED}"
    )


async def test_an_escalation_for_an_ended_exec_asks_nobody(tmp_path: Path, db_factory: Any) -> None:
    session = _session(tmp_path, db_factory)
    generation = session.security.exec_generation

    async def command_ends() -> None:
        pass

    await session.exec(command_ends)
    decision = await session.security.escalate_to_user(
        "a.example", {"kind": "domain_access", "command": "curl"}, exec_generation=generation
    )

    assert decision.allowed is False
    assert session.escalation_events() == []
    assert session.active.pending_escalations == []


async def test_a_cut_off_exec_cancels_its_review_and_reports_nothing(tmp_path: Path, db_factory: Any) -> None:
    session = _session(tmp_path, db_factory)
    reviewing, review_cancelled = asyncio.Event(), asyncio.Event()

    async def endless_review(*_args: object, **_kwargs: object) -> SentinelVerdict:
        reviewing.set()
        try:
            return await asyncio.Future()
        except asyncio.CancelledError:
            review_cancelled.set()
            raise

    session.review.side_effect = endless_review

    async def hangs() -> None:
        session.ask_for("a.example")
        await asyncio.Future()

    exec_task = asyncio.create_task(session.exec(hangs))
    await reviewing.wait()
    exec_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await exec_task
    await asyncio.wait_for(review_cancelled.wait(), timeout=5)
    assert session.security.take_messages_for_agent() == []


async def test_a_cancelled_escalation_waiter_closes_its_request(tmp_path: Path, db_factory: Any) -> None:
    session = _session(tmp_path, db_factory)
    waiter = asyncio.create_task(
        session.security.escalate_to_user(
            "a.example",
            {"kind": "domain_access", "command": "curl"},
            exec_generation=session.security.exec_generation,
        )
    )
    await _until(lambda: session.active.pending_escalations)

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert session.active.pending_escalations == []
    request, closing = session.escalation_events()
    assert closing["request_id"] == request["request_id"]
    assert (closing["decision"], closing["decision_source"], closing["message"]) == (
        "deny",
        "system",
        WAITER_CANCELLED_MESSAGE,
    )


async def test_an_exec_that_raised_still_waits_for_its_review_and_reports(tmp_path: Path, db_factory: Any) -> None:
    """The exec tool turns the error into its result, so the agent reads on and needs the report."""
    session = _session(tmp_path, db_factory)
    reviewing, verdict_ready = asyncio.Event(), asyncio.Event()

    async def slow_review(*_args: object, **_kwargs: object) -> SentinelVerdict:
        reviewing.set()
        await verdict_ready.wait()
        return SentinelVerdict(decision="allow", explanation="fits")

    session.review.side_effect = slow_review

    async def breaks() -> None:
        session.ask_for("a.example")
        await reviewing.wait()
        raise RuntimeError("exec stream broke")

    exec_task = asyncio.create_task(session.exec(breaks))
    await _until(lambda: reviewing.is_set() and session.coordinator.running_exec(session.session_id) is None)
    assert not exec_task.done()

    verdict_ready.set()
    with pytest.raises(RuntimeError, match="exec stream broke"):
        await exec_task

    assert session.security.take_messages_for_agent() == _report(
        "Access to a.example was still under security review when the command ended; "
        + "it would have been approved. Retry if you still need it."
    )


async def test_a_failed_sandbox_recreation_still_settles_the_first_run(tmp_path: Path, db_factory: Any) -> None:
    session = _session(tmp_path, db_factory, SentinelVerdict(decision="escalate", explanation="unknown site"))

    async def container_dies() -> None:
        session.ask_for("a.example")
        await _until(lambda: session.active.pending_escalations)
        raise ContainerGoneError("container-1")

    with pytest.raises(RuntimeError, match="no nodes"):
        await session.exec(container_dies, recreate_session=AsyncMock(side_effect=RuntimeError("no nodes")))

    assert session.active.pending_escalations == []
    assert [event.get("message") for event in session.escalation_events()] == [None, EXEC_ENDED_MESSAGE]
    assert session.security.take_messages_for_agent() == _report(f"Access to a.example{_UNANSWERED}")


def test_an_up_front_escalation_is_named_by_its_domains_and_credentials() -> None:
    pending = {
        "kind": "credential_access",
        "vault_path": "imap.example.com, vault/mail",
        "vault_paths": ["vault/mail"],
        "names": ["Mail"],
        "domains": ["imap.example.com"],
    }

    assert escalation_subject_for_agent(pending) == 'Access to imap.example.com, the credential "Mail" (vault/mail)'


def test_an_unknown_escalation_kind_is_refused() -> None:
    with pytest.raises(ValueError, match="Unknown escalation kind 'teleport'"):
        escalation_subject_for_agent({"kind": "teleport"})


async def test_a_push_escalation_nobody_answered_is_not_the_users_denial() -> None:
    security = SessionSecurity("s")
    security.set_user_escalation_callback(AsyncMock(return_value=None))
    sentinel = MagicMock(spec=Sentinel)
    sentinel.evaluate_push = AsyncMock(return_value=SentinelVerdict(decision="escalate", explanation="big change"))

    evaluation = await evaluate_push_with(
        security, sentinel, "refs/heads/main", True, pushed_change(), shared_artifacts=set(), flake_input_changes=[]
    )

    assert (evaluation.allowed, evaluation.rejection) == (False, "Denied: the request closed before the user answered.")


async def test_a_push_escalation_tells_the_user_where_files_are_missing_from_the_list() -> None:
    security = SessionSecurity("s")
    escalate = AsyncMock(return_value=None)
    security.set_user_escalation_callback(escalate)
    sentinel = MagicMock(spec=Sentinel)
    sentinel.evaluate_push = AsyncMock(return_value=SentinelVerdict(decision="escalate", explanation="big change"))
    change = pushed_change("a.md", "b.md").model_copy(
        update={"paths_left_out": [LeftOutPaths(directory="artifacts", count=3000)]}
    )

    await evaluate_push_with(
        security, sentinel, "refs/heads/main", True, change, shared_artifacts=set(), flake_input_changes=[]
    )

    assert escalate.await_args is not None
    context = next(arg for arg in escalate.await_args.args if isinstance(arg, dict))
    assert context["changed_files"] == ["a.md", "b.md"]
    assert context["changed_files_left_out"] == [{"directory": "artifacts", "count": 3000}]

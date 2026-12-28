"""Shared helpers for session tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

from pydantic_ai.models.test import TestModel

from carapace.bootstrap import ensure_data_dir
from carapace.builder.skill_builds import SkillBuilds
from carapace.builder.skill_updates import no_fetch_credentials
from carapace.config import build_config
from carapace.credentials import CredentialRegistry
from carapace.git.store import GitStore
from carapace.knowledge import KnowledgeRepoHandle
from carapace.models.config import Config
from carapace.models.credentials import CredentialRegistryProtocol
from carapace.models.git import LeftOutPaths
from carapace.models.session import SessionBudget, SessionState, TurnTrigger
from carapace.models.tooling import ToolResult
from carapace.models.user import UserConfig
from carapace.notifications.models import NotificationPreferences, NotificationSubscription
from carapace.notifications.presence import NotificationPresenceRegistry
from carapace.notifications.router import NotificationPayload, NotificationRouter
from carapace.notifications.store import NotificationStore
from carapace.sandbox.manager import SandboxManager
from carapace.security.context import ApprovalSource, ApprovalVerdict
from carapace.security.sentinel import Sentinel
from carapace.session import SessionEngine, SessionManager
from carapace.session.manager import SessionMeta
from carapace.session.types import ActiveSession, SessionSubscriber
from carapace.skill_usage import SkillUsageStore
from carapace.spans import SpanNotice
from carapace.usage import LlmContextStatus, LlmRequestState, LlmSource
from carapace.ws_models import ApprovalRequest, FinalStatus, QueuedMessage, ToolCallStream, TurnUsage, VisibilityChanged


def _patch_sentinel():
    """Patch Sentinel class so its instances pass isinstance checks."""
    mock_cls = MagicMock()
    mock_cls.return_value = MagicMock(spec=Sentinel)
    return patch("carapace.session.engine.Sentinel", mock_cls)


def _without_timestamp(event: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in event.items() if key != "timestamp"}


def _without_timestamps(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_without_timestamp(event) for event in events]


class _FakeSubscriber(SessionSubscriber):
    """Minimal subscriber that records calls."""

    def __init__(self) -> None:
        self.user_messages: list[str] = []
        self.token_chunks: list[str] = []
        self.thinking_chunks: list[str] = []
        self.errors: list[str] = []
        self.tracebacks: list[str | None] = []
        self.tool_results: list[ToolResult] = []
        self.error_events: list[tuple[str, bool]] = []
        self.cancelled: int = 0
        self.done_messages: list[tuple[str, TurnUsage]] = []
        self.title_updates: list[tuple[str, TurnUsage | None]] = []
        self.visibility_changes: list[VisibilityChanged] = []
        self.llm_activity_updates: list[LlmRequestState | None] = []
        self.llm_context_updates: list[tuple[LlmSource, str, LlmContextStatus]] = []
        self.span_updates: list[SpanNotice] = []
        self.status_updates: list[tuple[TurnUsage | None, SessionBudget]] = []
        self.tool_call_stream: list[ToolCallStream] = []
        self.tool_calls: list[tuple[str, str | None]] = []
        self.user_message_triggers: list[TurnTrigger | None] = []
        self.queue_updates: list[list[str]] = []

    async def on_queue(self, messages: list[QueuedMessage]) -> None:
        self.queue_updates.append([m.content for m in messages])

    async def on_user_message(
        self, content: str, *, turn_id: str, attachments: list | None = None, trigger: TurnTrigger | None = None
    ) -> None:
        self.user_messages.append(content)
        self.user_message_triggers.append(trigger)

    async def on_tool_call(
        self,
        tool: str,
        args: dict[str, Any],
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
        tool_call_id: str | None = None,
        approval_comment: str | None = None,
    ) -> None:
        self.tool_calls.append((tool, tool_call_id))

    async def on_tool_result(self, result: ToolResult) -> None:
        self.tool_results.append(result)

    async def on_tool_call_stream(self, msg: ToolCallStream) -> None:
        self.tool_call_stream.append(msg)

    async def on_token(self, content: str) -> None:
        self.token_chunks.append(content)

    async def on_thinking_token(self, content: str) -> None:
        self.thinking_chunks.append(content)

    async def on_done(
        self,
        content: str,
        usage: TurnUsage,
        *,
        turn_id: str,
        thinking: str | None = None,
        final_status: FinalStatus | None = None,
    ) -> None:
        self.done_messages.append((content, usage))

    async def on_error(self, detail: str, *, turn_id: str | None = None, traceback: str | None = None) -> None:
        self.errors.append(detail)
        self.error_events.append((detail, turn_id is not None))
        self.tracebacks.append(traceback)

    async def on_cancelled(self, *, turn_id: str) -> None:
        self.cancelled += 1

    async def on_approval_request(self, req: ApprovalRequest) -> None:
        pass

    async def on_domain_access_approval_request(self, request_id: str, domain: str, command: str) -> None:
        pass

    async def on_git_push_approval_request(
        self,
        request_id: str,
        ref: str,
        explanation: str,
        changed_files: list[str],
        changed_files_left_out: list[LeftOutPaths],
    ) -> None:
        pass

    async def on_title_update(self, title: str, usage: TurnUsage | None = None) -> None:
        self.title_updates.append((title, usage))

    async def on_visibility_changed(self, change: VisibilityChanged) -> None:
        self.visibility_changes.append(change)

    async def on_llm_activity(self, activity: LlmRequestState | None) -> None:
        self.llm_activity_updates.append(activity)

    async def on_llm_context(self, role: LlmSource, request_id: str, status: LlmContextStatus) -> None:
        self.llm_context_updates.append((role, request_id, status))

    async def on_span(self, notice: SpanNotice) -> None:
        self.span_updates.append(notice)

    async def on_status(
        self,
        *,
        agent_running: bool,
        usage: TurnUsage | None,
        llm_activity: LlmRequestState | None,
        budget: SessionBudget,
    ) -> None:
        self.status_updates.append((usage, budget))

    async def on_domain_info(
        self,
        domain: str,
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
    ) -> None:
        pass

    async def on_git_push_info(
        self,
        ref: str,
        decision: str,
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
        approval_comment: str | None = None,
    ) -> None:
        pass

    async def on_credential_info(
        self,
        vault_path: str,
        name: str,
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
    ) -> None:
        pass

    async def on_credential_approval_request(
        self,
        request_id: str,
        vault_paths: list[str],
        names: list[str],
        descriptions: list[str],
        domains: list[str],
        explanation: str,
    ) -> None:
        pass


async def _turn_finished(engine: SessionEngine, session_id: str) -> None:
    """Wait for the turn ``send_message`` started to end, instead of guessing how long it takes."""
    active = engine.get_active(session_id)
    assert active is not None and active.agent_task is not None
    await active.agent_task


async def _drain_background_tasks(active: ActiveSession) -> None:
    """Wait for the turn and the broadcasts it fired without awaiting: subscribers get those a loop turn later."""
    if active.agent_task is not None:
        await asyncio.gather(active.agent_task, return_exceptions=True)
    while active._pending_sends:
        await asyncio.gather(*tuple(active._pending_sends), return_exceptions=True)
        # A finished task leaves the set in its done callback, and awaiting tasks that are done already never
        # yields to the loop, so without this the loop spins and never runs that callback.
        await asyncio.sleep(0)


async def _until(condition: Callable[[], object], timeout: float = 5.0) -> None:
    """Wait until *condition* holds, for state another task sets up (an escalation, an approval request)."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


def _sandbox_refresh_snapshot_mock(engine: SessionEngine) -> AsyncMock:
    return cast(AsyncMock, cast(Any, engine._sandbox_mgr.refresh_sandbox_snapshot))


def _sandbox_reset_session_mock(engine: SessionEngine) -> AsyncMock:
    return cast(AsyncMock, cast(Any, engine._sandbox_mgr.reset_session))


def _sentinel_set_model_mock(active: ActiveSession) -> MagicMock:
    assert active.sentinel is not None
    return cast(MagicMock, cast(Any, active.sentinel.set_model))


def _make_engine(
    tmp_path: Path,
    *,
    session_factory,
    config: Config | None = None,
    credential_registry: CredentialRegistryProtocol | None = None,
    knowledge_repo_for_session: Callable[[str], KnowledgeRepoHandle] | None = None,
    memory_block_for: Callable[[str, SessionState], str] = lambda _user, _state: "",
    skill_builds: SkillBuilds | None = None,
    user_config_for: Callable[[str], UserConfig] = lambda _user: UserConfig(),
) -> SessionEngine:
    ensure_data_dir(tmp_path)
    if config is None:
        config = build_config(tmp_path)
    session_mgr = SessionManager(session_factory, tmp_path)
    sandbox_mgr = MagicMock(spec=SandboxManager)
    sandbox_mgr.refresh_sandbox_snapshot = AsyncMock()
    sandbox_mgr.reset_session = AsyncMock()
    registry_for_session = credential_registry or CredentialRegistry()
    git_store = MagicMock(spec=GitStore)

    async def credential_registry_for_session(_session_id: str) -> CredentialRegistryProtocol:
        return registry_for_session

    if knowledge_repo_for_session is None:
        handle = KnowledgeRepoHandle(
            owner="thies",
            knowledge_dir=tmp_path,
            git_store=git_store,
        )

        def knowledge_repo_for_session(_session_id: str) -> KnowledgeRepoHandle:
            return handle

    return SessionEngine(
        config=config,
        data_dir=tmp_path,
        session_mgr=session_mgr,
        sandbox_mgr=sandbox_mgr,
        skill_builds=skill_builds or SkillBuilds(None, no_fetch_credentials),
        skill_usage=SkillUsageStore(session_factory),
        credential_registry_for_session=credential_registry_for_session,
        knowledge_repo_for_session=knowledge_repo_for_session,
        memory_block_for=memory_block_for,
        allowed_skills_for=lambda _state: None,
        user_config_for=user_config_for,
        user_enabled=lambda _user: True,
        model_factory=lambda _name, *, user: TestModel(),
    )


class _FakePushService:
    """Takes every push, or rejects every one, and records its kind and notification id."""

    def __init__(self) -> None:
        self.rejects = False
        self.sent: list[tuple[str, str]] = []

    async def send_batch(
        self, subscriptions: list[NotificationSubscription], payload: NotificationPayload
    ) -> dict[str, bool]:
        self.sent.append((payload.kind, payload.notif_id))
        return {subscription.id: not self.rejects for subscription in subscriptions}


def _router_to_a_phone(session_factory) -> tuple[NotificationRouter, _FakePushService]:
    """A router that knows one device of thies; a second one on the same database stands for a restarted server."""
    store = NotificationStore(session_factory)
    store.upsert_subscription(
        user="thies",
        endpoint="https://push.example.test/phone",
        p256dh="key",
        auth="auth",
        device_name="Phone",
        notification_prefs=NotificationPreferences(),
        ttl=timedelta(days=30),
    )
    push_service = _FakePushService()
    router = NotificationRouter(
        store=store,
        presence=NotificationPresenceRegistry(ttl=timedelta(seconds=60)),
        sender=push_service,
        owner_for_session=lambda _session_id: "thies",
    )
    return router, push_service


def owned_session(sessions: SessionManager, session_id: str, user: str) -> None:
    """A saved user session owned by *user*, which is all the session store has to hold for sandbox tests."""
    sessions.save_state(SessionState.now(origin="user", session_id=session_id))
    sessions.save_meta(session_id, SessionMeta(user=user))

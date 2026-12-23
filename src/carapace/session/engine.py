"""Public session engine and cross-cutting session orchestration.

This module owns the long-lived SessionEngine that wires together session
state, security, sandbox integration, subscriber broadcasting and model
selection. Turn execution itself lives in session.turns; this file remains the
integration point that provides the concrete host behavior for that turn runner.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from collections.abc import Awaitable, Callable, Generator, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, get_args

from loguru import logger
from pydantic_ai.messages import (
    ModelMessage,
    ToolCallPart,
)

from ..agent.deps import Deps
from ..agent.history_compaction import HistoryCompactor
from ..agent.loop import run_agent_turn as _run_agent_turn
from ..builder.skill_builds import SkillBuilds
from ..credentials import SessionCredentialRegistry
from ..git.store import GitStore
from ..knowledge import KnowledgeRepoHandle, KnowledgeRepoResolver
from ..llm import ModelFactory, SlotLimitedModel
from ..models.compaction import CompactionReport, SessionCompaction, UncompactionReport
from ..models.config import Config
from ..models.credentials import CredentialRegistryProtocol
from ..models.session import (
    MemorySnapshot,
    ModelType,
    SessionAttributes,
    SessionFork,
    SessionOwner,
    SessionState,
    SessionStatus,
    SessionVisibility,
    VisibilityActor,
    VisibilityCause,
    VisibilityMove,
)
from ..models.skills import SkillInfo
from ..models.tooling import ToolCallCallback, ToolResult
from ..models.user import UserConfig
from ..notifications.router import NotificationRouter, build_foreground_notification_id
from ..sandbox.exec_scope import asking_exec
from ..sandbox.manager import SandboxManager
from ..security.context import RewindEntry, SessionSecurity, copy_sentinel_state
from ..security.sentinel import Sentinel
from ..skill_usage import SkillUsageStore
from ..spans import attach_sandbox_call
from ..usage import (
    LlmRequestLog,
    LlmRequestState,
    last_record_for_source,
)
from ..usage import (
    current_llm_request_state as _current_llm_request_state,
)
from ..ws_models import (
    ApprovalResponse,
    EscalationResponse,
    MessageQueued,
    MessageStarted,
    QueuedMessage,
    TurnMessage,
    VisibilityChanged,
)
from .approvals import SessionApprovalMixin
from .compaction import make_fold_message, slice_compacted_history, split_lead_folds
from .compaction_engine import (
    SessionCompactionMixin,
    fold_survival_for_events,
    history_for_folded_cut_turn,
    trim_compaction_tree,
)
from .errors import SessionConflictError, UnknownTargetError
from .manager import SessionManager
from .model_selection import SessionModelMixin
from .open_approvals import SESSION_CLOSED_MESSAGE
from .titler import generate_title
from .transcript import (
    CompletedEventTurn,
    completed_event_turns,
    completed_model_turn_end_indexes,
    history_for_completed_turn_count,
    is_terminal_history_message,
    is_turn_terminal_event,
    is_user_message_event,
    normalize_unattended_output_history,
    rebuild_model_history_from_events,
    task_output_text,
    turn_start_indexes,
)
from .turns import SessionTurnMixin
from .types import TURN_FAILED, TURN_INTERRUPTED, ActiveSession, SessionSubscriber, TurnEnd
from .usage_budget import SessionUsageBudgetMixin


# Compatibility shims for tests that patch helpers on carapace.session.engine.
def run_agent_turn(*args: Any, **kwargs: Any) -> Any:
    return _run_agent_turn(*args, **kwargs)


def current_llm_request_state() -> LlmRequestState | None:
    return _current_llm_request_state()


# The move carapace makes when a request waits on the user, and only then.
# Pushes are English, like the other notification texts; the web UI translates the cause itself.
_CAUSE_TEXT: dict[VisibilityCause, str] = {"needs_approval": "Needs approval"}
_SYSTEM_FORWARD = VisibilityMove(actor="system", reason=None, cause="needs_approval")


def _from_the_user(messages: Sequence[TurnMessage]) -> bool:
    """Whether *messages* hold one of the user's own, not only automation runs."""
    return any(message.trigger is None for message in messages)


def _awaits_user(active: ActiveSession) -> bool:
    return bool(active.pending_approval_requests or active.pending_escalations)


def _rewind_entry(kept_events: list[dict[str, Any]], removed_events: list[dict[str, Any]]) -> RewindEntry:
    kept_messages = [event["content"] for event in kept_events if is_user_message_event(event)]
    turn_starts = turn_start_indexes(kept_events + removed_events)
    return RewindEntry(
        user_message=kept_messages[-1] if kept_messages else None,
        removed_turns=sum(index >= len(kept_events) for index in turn_starts),
    )


class SessionEngine(
    SessionModelMixin,
    SessionUsageBudgetMixin,
    SessionApprovalMixin,
    SessionCompactionMixin,
    SessionTurnMixin,
):
    """Central session lifecycle manager.

    Owns all in-memory session state, security sessions, and agent execution.
    Channels (the WebSocket) subscribe to events and submit messages
        through this class. Agent turns survive transport disconnects, and LLM
        concurrency is bounded by a shared semaphore.

        Responsibility split:
        - session.types: shared session datatypes and subscriber protocol
        - session.turns: turn execution flow and failure/finalization helpers
        - this module: dependency wiring, lifecycle, approvals, broadcasts, and
            public session APIs
    """

    def __init__(
        self,
        *,
        config: Config,
        data_dir: Path,
        session_mgr: SessionManager,
        sandbox_mgr: SandboxManager,
        skill_builds: SkillBuilds,
        skill_usage: SkillUsageStore,
        credential_registry_for_session: Callable[[str], Awaitable[CredentialRegistryProtocol]],
        knowledge_repo_for_session: KnowledgeRepoResolver,
        memory_block_for: Callable[[str, SessionState], str],
        # The skills an automation lets a session it created see; None for every skill.
        allowed_skills_for: Callable[[SessionState], frozenset[str] | None],
        user_config_for: Callable[[str], UserConfig],
        user_enabled: Callable[[str], bool],
        model_factory: ModelFactory | None = None,
        notification_router: NotificationRouter | None = None,
        on_session_change: Callable[[str], None] | None = None,
    ) -> None:
        self._config = config
        self._data_dir = data_dir
        self._session_mgr = session_mgr
        self._sandbox_mgr = sandbox_mgr
        self._skill_builds = skill_builds
        self._skill_usage = skill_usage
        self._model_factory = model_factory
        self._credential_registry_for_session = credential_registry_for_session
        self._knowledge_repo_for_session = knowledge_repo_for_session
        # (owner, session state) -> the memory block for the session's agent prompt.
        self._memory_block_for = memory_block_for
        self._allowed_skills_for = allowed_skills_for
        self._user_config_for = user_config_for
        self._user_enabled = user_enabled
        self._notification_router = notification_router
        # Hears every change of a session's status (see session_statuses), for the live session list.
        self._on_session_change = on_session_change
        self._active: dict[str, ActiveSession] = {}
        self._llm_semaphore = asyncio.Semaphore(config.agent.max_parallel_llm)
        self._provider_compaction_rejected = set()

    async def _resolve_credential_registry(self, session_id: str) -> CredentialRegistryProtocol:
        return await self._credential_registry_for_session(session_id)

    def _session_credential_registry(self, session_id: str) -> CredentialRegistryProtocol:
        return SessionCredentialRegistry(
            session_id=session_id,
            resolve_registry=self._resolve_credential_registry,
        )

    # -- public access to file I/O manager --

    @property
    def session_mgr(self) -> SessionManager:
        return self._session_mgr

    @property
    def config(self) -> Config:
        return self._config

    async def clear_pending_notifications(self, session_id: str) -> None:
        active = self._active.get(session_id)
        if active is None or self._notification_router is None or not active.pending_notifications:
            return
        for notif_id in sorted(active.pending_notifications):
            await self._clear_pending_notification(active, session_id, notif_id)

    async def _clear_pending_notification(self, active: ActiveSession, session_id: str, notif_id: str) -> None:
        if self._notification_router is None:
            return
        pending_subscription_ids = active.pending_notifications.get(notif_id)
        if not pending_subscription_ids:
            return
        cleared = await self._notification_router.clear_notifications(
            session_id=session_id,
            notif_id=notif_id,
            subscription_ids=set(pending_subscription_ids),
        )
        remaining_subscription_ids = pending_subscription_ids - cleared.delivered_subscription_ids
        if remaining_subscription_ids:
            active.pending_notifications[notif_id] = remaining_subscription_ids
            return
        active.pending_notifications.pop(notif_id, None)

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    def _repo_handle_for_session(self, session_id: str) -> KnowledgeRepoHandle:
        return self._knowledge_repo_for_session(session_id)

    def _knowledge_dir_for_session(self, session_id: str) -> Path:
        return self._repo_handle_for_session(session_id).knowledge_dir

    def _git_store_for_session(self, session_id: str) -> GitStore:
        return self._repo_handle_for_session(session_id).git_store

    def _skill_catalog_for_session(self, session_id: str) -> list[SkillInfo]:
        """The catalog in the session's agent prompt; the current one before the session has a prompt."""
        active = self._active.get(session_id)
        if active is not None and active.state.skill_catalog is not None:
            return active.state.skill_catalog
        state = active.state if active is not None else self._session_mgr.load_state(session_id)
        if state is None:
            raise KeyError(f"Session {session_id} not found")
        return self._current_skill_catalog(state)

    def _current_skill_catalog(self, state: SessionState) -> list[SkillInfo]:
        """The builds' catalog, cut to the skills the session's automation allows."""
        catalog = self._skill_builds.catalog(self._knowledge_dir_for_session(state.session_id))
        allowed = self._allowed_skills_for(state)
        return catalog if allowed is None else [skill for skill in catalog if skill.name in allowed]

    async def _ensure_skill_catalog(self, active: ActiveSession) -> None:
        """Take the session's skill catalog from the builds once and keep it, like the memory block.

        The catalog is in the cached prompt prefix, so a skill pushed mid-session shows up there only after
        compaction; `read_skill` finds it by name right away.
        """
        if active.state.skill_catalog is not None:
            return
        knowledge_dir = self._knowledge_dir_for_session(active.state.session_id)
        await self._skill_builds.refresh(knowledge_dir)
        active.state.skill_catalog = self._current_skill_catalog(active.state)
        self._session_mgr.save_state(active.state)

    @property
    def sandbox_mgr(self) -> SandboxManager:
        return self._sandbox_mgr

    # -- session lifecycle --

    def close_orphaned_approval_requests(self) -> None:
        """Deny approval requests whose turn died with the previous server process.

        Only valid at startup: with an active session, a running turn could still answer
        its requests.
        """
        if self._active:
            raise RuntimeError("Orphaned approvals can only be closed before any session is active")
        for session_id in self._session_mgr.session_ids_with_open_approval_requests():
            self._close_open_approval_requests(session_id)
            # The requests that brought it forward are gone with them; nothing waits on the user any more.
            state = self._session_mgr.load_state(session_id)
            if state is not None and state.latest_move == _SYSTEM_FORWARD:
                self._record_move(state, "background", actor="system")

    def close_cut_off_turns(self) -> None:
        """End the turns that died with the previous server process. Only valid at startup, like
        ``close_orphaned_approval_requests``, whose closing events belong inside these turns: call it first."""
        if self._active:
            raise RuntimeError("Cut-off turns can only be closed before any session is active")
        for session_id in self._session_mgr.session_ids_with_cut_off_turn():
            try:
                self._close_cut_off_turn(session_id)
            except Exception:
                # One session with events nobody foresaw must not keep the server from starting for all others.
                logger.exception(f"Could not close the cut-off turn of session {session_id}")

    def _ensure_active(self, session_id: str) -> ActiveSession:
        """Return or create the in-memory ``ActiveSession`` for *session_id*."""
        if session_id in self._active:
            return self._active[session_id]

        state = self._session_mgr.resume_session(session_id)
        if state is None:
            raise KeyError(f"Session {session_id} not found on disk")
        owner = self._session_mgr.load_meta(session_id).user

        security = SessionSecurity(
            session_id,
            session_factory=self._session_mgr.session_factory,
            max_sentinel_calls_per_exec=self._config.agent.max_sentinel_calls_per_exec,
            sentinel_domain_batch_window_ms=self._config.agent.sentinel_domain_batch_window_ms,
            unattended=state.attributes.unattended,
            ask_mode=state.attributes.ask_mode,
            yolo_mode=state.attributes.yolo_mode,
        )
        security.load_sentinel_state()
        knowledge_dir = self._knowledge_dir_for_session(session_id)
        sentinel = Sentinel(
            model=state.sentinel_model_name or self._default_model_id(owner, "sentinel"),
            user=owner,
            knowledge_dir=knowledge_dir,
            skill_builds=self._skill_builds,
            llm_slots=self._llm_semaphore,
            unattended=state.attributes.unattended,
            ask_mode=state.attributes.ask_mode,
            timeout=timedelta(seconds=self._config.agent.sentinel_timeout_seconds),
            model_factory=self._model_factory,
            model_entry_resolver=self._resolve_model_entry,
            compactor=lambda messages, system_prompt: self.compact_sentinel_conversation(
                session_id, messages, system_prompt
            ),
            provider_compaction=self.sentinel_provider_compaction,
            on_provider_compaction_rejected=lambda model_id, reason: self.reject_provider_compaction(
                self._active[session_id], model_id, reason
            ),
        )
        usage_tracker = self._session_mgr.load_usage(session_id)
        # After every model request of every role: a killed server loses at most the one that was running.
        usage_tracker.observe(lambda: self._session_mgr.save_usage(session_id, usage_tracker))
        llm_log = self._session_mgr.load_llm_request_log(session_id)
        stale_llm_state = self._session_mgr.load_llm_request_state(session_id)
        if stale_llm_state is not None:
            logger.warning(f"Clearing stale in-flight LLM activity for session {session_id}")
            self._session_mgr.clear_llm_request_state(session_id)

        active = ActiveSession(
            state=state,
            owner=owner,
            security=security,
            sentinel=sentinel,
            usage_tracker=usage_tracker,
            llm_request_log=llm_log,
            agent_model_name=state.agent_model_name,
            sentinel_model_name=state.sentinel_model_name,
            title_model_name=state.title_model_name,
            compaction_model_name=state.compaction_model_name,
        )
        self._drop_invalid_overrides(active, get_args(ModelType))
        self._active[session_id] = active

        # Wire security callbacks so domain escalation / info works
        # even outside an agent turn (e.g. during sandbox setup).
        security.set_user_escalation_callback(self._make_escalation_cb(active))
        security.set_domain_info_callback(self._make_domain_info_cb(active))
        security.set_push_info_callback(self._make_push_info_cb(active))
        security.set_credential_info_callback(self._make_credential_info_cb(active))

        # Register a domain-approval callback so the sandbox proxy can
        # evaluate domain requests through the per-session sentinel.
        self._sandbox_mgr.set_domain_approval_callback(
            session_id,
            self._make_domain_eval_cb(security, sentinel, active),
        )
        # Register a domain-notify callback so skill-granted and bypass
        # domain accesses also emit UI events.
        self._sandbox_mgr.set_domain_notify_callback(
            session_id,
            self._make_domain_info_cb(active),
        )
        self._sandbox_mgr.set_exec_end_callback(session_id, self._make_exec_end_cb(active, security))

        return active

    def get_active(self, session_id: str) -> ActiveSession | None:
        """Return the ``ActiveSession`` if loaded, else ``None``."""
        return self._active.get(session_id)

    def sessions_awaiting_approval(self, owner: str) -> list[SessionState]:
        """*owner*'s sessions whose running turn is parked on an approval or escalation, latest first."""
        waiting = [active.state for active in self._active.values() if active.owner == owner and _awaits_user(active)]
        return sorted(waiting, key=lambda state: state.last_active, reverse=True)

    def session_statuses(self, session_ids: list[str]) -> dict[str, SessionStatus]:
        unread = self._session_mgr.unread_sessions(session_ids)
        failed = self._session_mgr.failed_sessions(session_ids)
        statuses: dict[str, SessionStatus] = {}
        for session_id in session_ids:
            active = self._active.get(session_id)
            statuses[session_id] = SessionStatus(
                needs_you=active is not None and _awaits_user(active),
                running=self.is_agent_running(session_id),
                unread=session_id in unread,
                failed=session_id in failed,
            )
        return statuses

    def mark_read(self, session_id: str) -> None:
        if self._session_mgr.mark_read(session_id):
            self._session_changed(session_id)

    def _record_reply(self, session_id: str) -> None:
        """A reply the user watches land is read at once; any other one waits for them."""
        watched = self._notification_router is not None and self._notification_router.is_session_actively_handled(
            session_id
        )
        self._session_mgr.record_reply(session_id, read=watched)

    def _session_changed(self, session_id: str) -> None:
        if self._on_session_change is not None:
            self._on_session_change(session_id)

    def _sync_active_session_policy(self, active: ActiveSession) -> None:
        if active.security is not None:
            active.security.set_policy(
                unattended=active.state.attributes.unattended,
                ask_mode=active.state.attributes.ask_mode,
                yolo_mode=active.state.attributes.yolo_mode,
            )
        if active.sentinel is not None:
            active.sentinel.set_policy(
                ask_mode=active.state.attributes.ask_mode,
                unattended=active.state.attributes.unattended,
            )

    def update_active_state(self, session_id: str, **changes: Any) -> None:
        """Apply explicit field updates to the in-memory state for a loaded session."""
        active = self._active.get(session_id)
        if active is not None:
            for field_name, value in changes.items():
                if field_name not in SessionState.model_fields:
                    raise AttributeError(f"Unknown SessionState field: {field_name}")
                if hasattr(value, "model_copy"):
                    value = value.model_copy(deep=True)
                setattr(active.state, field_name, value)
            if "attributes" in changes:
                self._sync_active_session_policy(active)

    def running_session_ids(self) -> list[str]:
        return [session_id for session_id in self._active if self.is_agent_running(session_id)]

    def is_agent_running(self, session_id: str) -> bool:
        active = self._active.get(session_id)
        return active is not None and active.agent_task is not None and not active.agent_task.done()

    def is_busy(self, session_id: str) -> bool:
        """A turn runs or the history is being rewritten: nothing new may start now."""
        active = self._active.get(session_id)
        return self.is_agent_running(session_id) or (active is not None and active.rewriting_history)

    @contextlib.contextmanager
    def attach_sandbox_call(self, session_id: str) -> Generator[None]:
        """Tie a call from inside *session_id*'s sandbox to what it belongs to: its spans nest in the session's
        running turn, and what its review records goes to the exec that runs now."""
        active = self._active.get(session_id)
        with (
            attach_sandbox_call(active.turn_trace if active is not None else None),
            asking_exec(self._sandbox_mgr.running_exec(session_id)),
        ):
            yield

    def get_or_activate(self, session_id: str) -> ActiveSession:
        """Return (or load) the ``ActiveSession``."""
        return self._ensure_active(session_id)

    def deactivate(self, session_id: str) -> None:
        """Remove in-memory state when a session is no longer needed."""
        active = self._active.pop(session_id, None)
        if active and active.agent_task and not active.agent_task.done():
            active.agent_task.cancel()
        if active and active.pending_escalations:
            # Nobody can answer them any more; a push from the UI would otherwise wait forever.
            self._close_open_escalations(session_id, SESSION_CLOSED_MESSAGE)
            active.escalation_waiters.release_all()
            active.pending_escalations.clear()
        self._sandbox_mgr.set_domain_approval_callback(session_id, None)
        self._sandbox_mgr.set_domain_notify_callback(session_id, None)
        self._sandbox_mgr.set_exec_end_callback(session_id, None)

    # -- subscribers --

    def subscribe(self, session_id: str, sub: SessionSubscriber) -> ActiveSession:
        """Attach a subscriber and return the ``ActiveSession``."""
        active = self._ensure_active(session_id)
        if sub not in active.subscribers:
            active.subscribers.append(sub)
        return active

    def unsubscribe(self, session_id: str, sub: SessionSubscriber) -> None:
        """Detach a subscriber.  Does NOT cancel agent work or destroy security."""
        active = self._active.get(session_id)
        if active:
            with contextlib.suppress(ValueError):
                active.subscribers.remove(sub)
            # When all subscribers disconnect and no task is running we can
            # flush usage to disk, but keep the active session alive.
            if not active.subscribers and (active.agent_task is None or active.agent_task.done()):
                self._session_mgr.save_llm_request_log(session_id, active.llm_request_log)
                if active.llm_request_state is not None:
                    self._session_mgr.save_llm_request_state(session_id, active.llm_request_state)

    # -- broadcasting helpers --

    async def _broadcast(
        self,
        active: ActiveSession,
        method: str,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        async def notify(sub: SessionSubscriber) -> None:
            try:
                await getattr(sub, method)(*args, **kwargs)
            except Exception as exc:
                logger.warning(f"Subscriber broadcast {method} failed: {exc}")

        # All at once, so several clients that stopped reading cost one send timeout and not one each. Started
        # eagerly: as long as every client reads, the messages are out without anything else running in between.
        await asyncio.gather(*[asyncio.Task(notify(sub), eager_start=True) for sub in list(active.subscribers)])

    # -- agent execution --

    def _build_deps(
        self,
        active: ActiveSession,
        *,
        tool_call_callback: ToolCallCallback | None = None,
        tool_result_callback: Callable[[ToolResult], None] | None = None,
        compact_history: HistoryCompactor | None = None,
        hand_over_messages: Callable[[], list[str]] | None = None,
    ) -> Deps:
        assert active.security is not None and active.sentinel is not None
        self.assert_models_enabled(active)
        # Built now rather than at the first review, so that the turn reports a sentinel model it can't use.
        _ = active.sentinel.agent
        session_id = active.state.session_id
        agent_model_id = self.model_id(active, "agent")
        agent_model = active.agent_model
        if agent_model is None:
            # Built on first use (startup has no provider credentials yet) and cached per session,
            # never shared across sessions: the model carries its owner's provider credentials.
            agent_model = self._resolve_model(agent_model_id, active.owner)
            active.agent_model = agent_model

        def _append_session_events(events: list[dict[str, Any]]) -> None:
            self._session_mgr.append_events(session_id, events)

        def _load_session_events() -> list[dict[str, Any]]:
            return self._session_mgr.load_events(session_id)

        knowledge_dir = self._knowledge_dir_for_session(session_id)

        return Deps(
            config=self._config,
            data_dir=self._data_dir,
            knowledge_dir=knowledge_dir,
            session_state=active.state,
            security=active.security,
            git_store=self._git_store_for_session(session_id),
            skill_catalog=self._skill_catalog_for_session(session_id),
            allowed_skills=self._allowed_skills_for(active.state),
            skill_builds=self._skill_builds,
            agent_model=SlotLimitedModel(agent_model, self._llm_semaphore),
            agent_model_id=agent_model_id,
            tool_call_callback=tool_call_callback,
            tool_result_callback=tool_result_callback,
            append_session_events=_append_session_events,
            load_session_events=_load_session_events,
            save_session_state=lambda: self._session_mgr.save_state(active.state),
            record_skill_use=lambda skill: self._skill_usage.record(active.owner, skill),
            move_session=lambda visibility, reason: self.set_visibility(
                session_id, visibility, actor="agent", reason=reason
            ),
            usage_tracker=active.usage_tracker,
            autonomy=active.autonomy,
            compact_history=compact_history,
            provider_compaction=self.agent_provider_compaction(active),
            reject_provider_compaction=lambda reason: self.reject_provider_compaction(active, agent_model_id, reason),
            sandbox=self._sandbox_mgr,
            credential_registry=self._session_credential_registry(session_id),
            vended_credentials=active.vended_credentials,
            hand_over_messages=hand_over_messages,
        )

    def _ensure_memory_snapshot(self, active: ActiveSession) -> None:
        if active.state.memory is not None:
            return
        text = self._memory_block_for(active.owner, active.state)
        active.state.memory = MemorySnapshot(text=text, as_of=datetime.now(tz=UTC))
        self._session_mgr.save_state(active.state)

    def _assert_idle_and_unarchived(self, active: ActiveSession) -> None:
        """Refuse what changes the conversation while a turn runs or the session is archived."""
        if active.agent_task and not active.agent_task.done():
            raise SessionConflictError("Agent is busy — cancel first")
        if active.rewriting_history:
            raise SessionConflictError("The history is being compacted; try again when it is done")
        self._assert_unarchived(active)

    def _assert_unarchived(self, active: ActiveSession) -> None:
        if active.state.attributes.archived:
            raise SessionConflictError("Archived sessions must be unarchived before use")

    async def send_message(
        self, session_id: str, message: TurnMessage, *, interrupt: bool = False
    ) -> MessageStarted | MessageQueued:
        """Start a turn with the whole queue and then *message* when the session is idle, or queue *message*.

        *interrupt* stops the running turn too; its end then starts the next turn from the queue.
        """
        active = self._ensure_active(session_id)
        self._assert_unarchived(active)
        if not self.is_busy(session_id):
            # Decided and claimed with no await in between: a concurrent send finds the session busy.
            return MessageStarted(turn_id=await self._start_turn(active, [*self._take_queue(active), message]))
        queued = self._enqueue(active, message)
        if interrupt and self.is_agent_running(session_id):
            await self.submit_cancel(session_id)
        return queued

    async def submit_run(self, session_id: str, run: TurnMessage) -> MessageStarted | MessageQueued:
        """Start a turn with an automation's *run* when the session is idle and its queue empty, or queue it.

        Unlike a send, a run never takes the queue along: a queue that waits at an idle session stalled after a
        failed turn, and runs restarting it could drive a failing session into a loop.
        """
        active = self._ensure_active(session_id)
        self._assert_unarchived(active)
        if not self.is_busy(session_id) and not self._session_mgr.load_queue(session_id):
            # A run says nothing about the user being around: the pending pushes stay.
            return MessageStarted(turn_id=self._claim_turn(active, [run]))
        return self._enqueue(active, run)

    def _enqueue(self, active: ActiveSession, message: TurnMessage) -> MessageQueued:
        queued = self._session_mgr.enqueue(active.state.session_id, message)
        self._queue_changed(active)
        return MessageQueued(queued_message_id=queued.id)

    def recall_queued_message(self, session_id: str, message_id: str) -> QueuedMessage:
        """Take a message back out of the queue, unless a turn already took it."""
        active = self._ensure_active(session_id)
        self._assert_unarchived(active)
        message = self._session_mgr.take_queued(session_id, message_id)
        if message is None:
            raise SessionConflictError("The message is no longer queued")
        if message.run_id is not None:
            self._session_mgr.runs.cancel_queued(message.run_id)
        self._queue_changed(active)
        return message

    async def send_queued_message_now(self, session_id: str, message_id: str) -> None:
        """Hand a queued message to the running turn at its next model call. In an idle session (a queue a
        failed turn left) it starts a turn with the whole queue, in order."""
        active = self._ensure_active(session_id)
        self._assert_unarchived(active)
        if self.is_busy(session_id):
            if not self._session_mgr.mark_send_now(session_id, message_id):
                raise SessionConflictError("The message is no longer queued")
            self._queue_changed(active)
            return
        if all(message.id != message_id for message in self._session_mgr.load_queue(session_id)):
            raise SessionConflictError("The message is no longer queued")
        await self._start_turn(active, self._take_queue(active))

    def _take_queue(self, active: ActiveSession) -> list[TurnMessage]:
        messages: list[TurnMessage] = [*self._session_mgr.take_queue(active.state.session_id)]
        if messages:
            self._queue_changed(active)
        return messages

    def _queue_changed(self, active: ActiveSession) -> None:
        # Scheduled, not awaited: the queue changes where nothing may wait (between a decision and a claim).
        self._broadcast_later(active, "on_queue", self._session_mgr.load_queue(active.state.session_id))

    def _flush_queue(self, active: ActiveSession) -> None:
        """Start the next turn from the whole queue, if anything waits and nothing else runs."""
        if self.is_busy(active.state.session_id) or active.state.attributes.archived:
            return
        messages = self._take_queue(active)
        if not self._user_enabled(active.owner):
            messages = self._without_runs(messages)
        if messages:
            self._claim_turn(active, messages)
            # Like a start by the user, unless only runs waited.
            if _from_the_user(messages):
                self._schedule(active, self.clear_pending_notifications(active.state.session_id))

    def _without_runs(self, messages: list[TurnMessage]) -> list[TurnMessage]:
        """*messages* without the automation runs among them, which end cancelled.

        Left in the queue, they would hold up the automation once its owner is enabled again: a new run only joins
        a queue that waits.
        """
        for message in messages:
            if message.run_id is not None:
                self._session_mgr.runs.cancel_queued(message.run_id)
        return [message for message in messages if message.run_id is None]

    def _turn_ended(
        self,
        active: ActiveSession,
        messages: list[TurnMessage],
        turn_id: str,
        first_event: int,
        task: asyncio.Task[TurnEnd],
    ) -> None:
        # Only a turn that answered flushes here, a task_failed verdict included; the user's Stop flushes in
        # submit_cancel. Any other end leaves the queue alone: a turn that raised, so a session that keeps failing
        # does not run into the same failure again by itself, and a cancel at shutdown or on delete, so the queue
        # waits across the restart.
        if task.cancelled():
            self._close_cancelled_turn(active, messages, turn_id, first_event)
            end = TURN_INTERRUPTED
        elif (exc := task.exception()) is not None:
            logger.opt(exception=exc).error(f"Turn task of session {active.state.session_id} failed")
            end = TURN_FAILED
        else:
            end = task.result()
        # Its end is in the events now; before the queue's flush claims the next turn.
        active.state.running_turn_id = None
        self._session_mgr.save_state(active.state)
        answered = end.answered
        # A run whose turn was stopped is already cancelled (submit_cancel): one that ends interrupted here was cut
        # off (shutdown, delete), which the run counts as failed.
        self._session_mgr.runs.end_turn(active.state.session_id, turn_id, "ok" if end.status == "ok" else "failed")
        if answered:
            self._flush_queue(active)
        elif self._session_mgr.clear_send_now(active.state.session_id):
            # "Send now" only means something to a running turn: what stays queued waits unmarked.
            self._queue_changed(active)

    async def _start_turn(
        self, active: ActiveSession, messages: list[TurnMessage], *, retried_turn_id: str | None = None
    ) -> str:
        """Start an agent turn on *messages* for an action of the user's (send, Retry, send now) and return its id.

        A Retry names the turn it runs again: that turn's runs follow the new attempt.
        """
        turn_id = self._claim_turn(active, messages)
        if retried_turn_id is not None:
            # Before the await: nothing may end the new attempt while its runs still point at the old one.
            self._session_mgr.runs.retry(
                active.state.session_id, turn_id, retried_turn_id, turn_messages=active.turn_messages
            )
        # The user started it, so they are around: the previous turn's pending pushes go.
        await self.clear_pending_notifications(active.state.session_id)
        return turn_id

    def _claim_turn(self, active: ActiveSession, messages: list[TurnMessage]) -> str:
        """Claim the session for a turn on *messages* and return its id; no await, so a concurrent send finds it
        busy."""
        self._assert_idle_and_unarchived(active)

        # Drain leftover approval responses
        while not active.tool_approval_queue.empty():
            active.tool_approval_queue.get_nowait()

        if (run := next((m.run_context for m in reversed(messages) if m.run_context is not None), None)) is not None:
            active.state.latest_automation_run = run
            self._session_mgr.save_state(active.state)

        turn_id = secrets.token_hex(4)
        active.state.running_turn_id = turn_id
        self._session_mgr.save_state(active.state)
        # Before the task can be cancelled: whatever stops it, the messages are in the transcript.
        first_event = self._record_user_messages(active, messages, turn_id)
        active.turn_messages = 0
        self._join_turn(active, messages, turn_id)
        task = asyncio.create_task(
            self._run_turn(active, messages, turn_id=turn_id, turn_event_start=first_event),
            name=f"agent-turn-{active.state.session_id}",
        )
        task.add_done_callback(partial(self._turn_ended, active, messages, turn_id, first_event))
        active.agent_task = task
        return turn_id

    async def retry_latest_turn(self, session_id: str) -> str:
        """Drop the latest completed turn and run all its user messages again, stacked; returns the new turn's id."""
        active = self._ensure_active(session_id)
        self._assert_idle_and_unarchived(active)

        events = self._truncate_incomplete_events(self._session_mgr.load_events(session_id))
        turns = self._completed_event_turns(events)
        if not turns:
            raise SessionConflictError("No completed turn available to retry")

        target = turns[-1]
        messages = [
            TurnMessage.from_event(event)
            for event in events[target.start_event_index : target.end_event_index + 1]
            if is_user_message_event(event)
        ]
        self._rewrite_session_transcript(active, events[: target.start_event_index])
        return await self._start_turn(
            active,
            [*messages, *self._take_queue(active)],
            retried_turn_id=events[target.start_event_index].get("turn_id"),
        )

    async def reset_to_turn(self, session_id: str, event_index: int) -> None:
        """Cut the conversation back to the event at *event_index*, which stays."""
        active = self._ensure_active(session_id)
        self._assert_idle_and_unarchived(active)

        events = self._truncate_incomplete_events(self._session_mgr.load_events(session_id))
        result = self._sliced_transcript_for_event_cut(session_id, events, event_index)
        if result is None:
            raise UnknownTargetError(f"Unknown reset target: event {event_index}")

        prefix_events, history, tree = result
        self._save_rewound_transcript(active, prefix_events, history, tree)

    def fork_session(
        self,
        session_id: str,
        *,
        event_index: int,
        unattended: bool | None = None,
        ask_mode: bool | None = None,
        yolo_mode: bool | None = None,
    ) -> SessionState:
        active = self._ensure_active(session_id)
        if active.agent_task and not active.agent_task.done():
            msg = "Agent is busy — cancel first"
            raise RuntimeError(msg)

        source_meta = self._session_mgr.load_meta(session_id)
        source_state = active.state.model_copy(deep=True)
        events = self._truncate_incomplete_events(self._session_mgr.load_events(session_id))
        result = self._sliced_transcript_for_event_cut(session_id, events, event_index)
        if result is None:
            msg = "Unknown fork target"
            raise ValueError(msg)

        forked_events, forked_history, forked_tree = result
        forked_at_tip = event_index == len(events) - 1
        target_unattended = source_state.attributes.unattended if unattended is None else unattended
        target_ask_mode = source_state.attributes.ask_mode if ask_mode is None else ask_mode
        target_yolo_mode = source_state.attributes.yolo_mode if yolo_mode is None else yolo_mode
        if source_state.attributes.unattended and not target_unattended:
            forked_history = self._normalize_unattended_output_history(forked_history)

        now = datetime.now(tz=UTC)
        forked_session_id = f"{now:%Y-%m-%d-%H-%M}-{secrets.token_hex(4)}"
        forked_state = source_state.model_copy(
            deep=True,
            update={
                "session_id": forked_session_id,
                # The user forks, so even an automation run's fork is the user's session.
                "origin": "user",
                "owner": None,
                "visibility": "foreground",
                "latest_move": None,
                "title": f"{source_state.title} (Copy)" if source_state.title else None,
                "created_at": now,
                "last_active": now,
                "attributes": SessionAttributes(
                    private=source_state.attributes.private,
                    unattended=target_unattended,
                    ask_mode=target_ask_mode,
                    yolo_mode=target_yolo_mode,
                ),
                "knowledge_last_committed_at": None,
                "knowledge_last_archive_path": None,
                "knowledge_last_export_hash": None,
                "knowledge_last_commit_trigger": None,
                "forked_from": SessionFork(session_id=session_id, event_count=len(forked_events)),
            },
        )

        self._session_mgr.save_state(forked_state)
        self._session_mgr.save_meta(forked_session_id, source_meta.model_copy(deep=True))
        self._session_mgr.save_events(forked_session_id, forked_events)
        self._session_mgr.save_history(forked_session_id, forked_history)
        self._session_mgr.save_compaction(forked_session_id, forked_tree)
        copy_sentinel_state(self._session_mgr.session_factory, session_id, forked_session_id)
        self._session_mgr.clear_llm_request_state(forked_session_id)
        self._session_mgr.clear_sandbox_snapshot(forked_session_id)

        # Seed the context-distribution gauge from the source's last agent request, but only when
        # forking at the tip: for an earlier turn the source's shape reflects more context than the
        # fork actually holds. Cost/usage still start empty — no billing is carried over.
        if forked_at_tip:
            source_rec = last_record_for_source(self._session_mgr.load_llm_request_log(session_id), "agent")
            if source_rec is not None:
                self._session_mgr.save_llm_request_log(forked_session_id, LlmRequestLog(records=[source_rec]))

        return forked_state

    async def submit_cancel(self, session_id: str) -> None:
        """Cancel the running agent turn for *session_id*."""
        active = self._active.get(session_id)
        if active is None or active.agent_task is None or active.agent_task.done():
            raise SessionConflictError("No turn is running")
        task = active.agent_task
        # Before the cancel: the turn's end counts a run it cut off as failed, unless it was stopped.
        self._session_mgr.runs.stop(session_id)
        task.cancel()
        active.tool_approval_queue.put_nowait(None)
        active.escalation_waiters.release_all()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        if active.agent_task is task:
            active.agent_task = None
        # Stop ends this turn, not what was queued for the next.
        self._flush_queue(active)

    async def answer_request(self, session_id: str, request_id: str, *, allowed: bool, message: str | None) -> None:
        """Answer the running turn's open approval or escalation request *request_id*, whichever it is."""
        active = self._active.get(session_id)
        if active is not None and any(r["tool_call_id"] == request_id for r in active.pending_approval_requests):
            response: ApprovalResponse | EscalationResponse = ApprovalResponse(
                tool_call_id=request_id, approved=allowed, message=message
            )
        elif active is not None and any(e["request_id"] == request_id for e in active.pending_escalations):
            response = EscalationResponse(
                request_id=request_id, decision="allow" if allowed else "deny", message=message
            )
        else:
            raise UnknownTargetError(f"No open approval request {request_id}")
        await self.submit_approval(session_id, response)

    async def submit_approval(
        self,
        session_id: str,
        response: ApprovalResponse | EscalationResponse,
    ) -> None:
        """Forward an approval / escalation response to the running turn that waits for it."""
        active = self._active.get(session_id)
        if isinstance(response, ApprovalResponse):
            tool_call_id = response.tool_call_id
            if active is None or not any(r["tool_call_id"] == tool_call_id for r in active.pending_approval_requests):
                raise UnknownTargetError(f"No open approval request {tool_call_id}")
            # Answered, so no longer open: a second answer is refused, and the session stops waiting on it.
            active.pending_approval_requests = [
                r for r in active.pending_approval_requests if r["tool_call_id"] != tool_call_id
            ]
            active.tool_approval_queue.put_nowait(response)
        elif active is None or not active.escalation_waiters.answer(response):
            raise UnknownTargetError(f"No open approval request {response.request_id}")

    def set_owner(self, session_id: str, owner: SessionOwner | None) -> None:
        active = self._active.get(session_id)
        state = active.state if active is not None else self._session_mgr.load_state(session_id)
        if state is None:
            raise KeyError(session_id)
        state.owner = owner
        self._session_mgr.save_state(state)
        self._session_changed(session_id)

    async def set_visibility(
        self,
        session_id: str,
        visibility: SessionVisibility,
        *,
        actor: VisibilityActor,
        reason: str | None = None,
        cause: VisibilityCause | None = None,
    ) -> None:
        """Move the session; every move of the user, the agent and carapace goes through here. See _record_move."""
        active = self._active.get(session_id)
        state = active.state if active is not None else self._session_mgr.load_state(session_id)
        if state is None:
            raise KeyError(session_id)
        change = self._record_move(state, visibility, actor=actor, reason=reason, cause=cause)
        if change is None:
            return
        if active is not None:
            await self._broadcast(active, "on_visibility_changed", change)
        self._session_changed(session_id)
        if change.visibility == "foreground" and (change.reason or change.cause):
            await self._notify_came_forward(active, state, change)
        elif change.actor == "system" and active is not None and active.approval_notification is not None:
            # The request is answered: its "Needs approval" push would outlive it.
            await self._clear_pending_notification(active, session_id, active.approval_notification)
            active.approval_notification = None

    async def _notify_came_forward(
        self, active: ActiveSession | None, state: SessionState, change: VisibilityChanged
    ) -> None:
        """One push per call for attention. carapace's move for a request the user has to answer pushes only when
        nothing else announces it: an escalation (domain, credential, git push) has its own push, a plain tool
        approval has none."""
        if self._notification_router is None:
            return
        if change.actor == "system" and active is not None and active.pending_escalations:
            return
        # The agent gives a reason, carapace a cause; set_visibility pushes only moves with one of them.
        body = change.reason or (_CAUSE_TEXT[change.cause] if change.cause else "")
        delivered = await self._notification_router.dispatch_foreground(
            session_id=state.session_id,
            event_index=change.event_index,
            title=state.title or "Session needs you",
            reason=body,
        )
        if active is None:
            return
        notif_id = build_foreground_notification_id(state.session_id, change.event_index)
        if delivered.delivered_subscription_ids:
            active.pending_notifications[notif_id] = delivered.delivered_subscription_ids
        # The turn's own completion push would ask a second time, unless this one reached no subscription at all.
        if delivered.attempted_subscription_ids:
            active.asked_for_attention = True
        if change.actor == "system":
            active.approval_notification = notif_id

    def _record_move(
        self,
        state: SessionState,
        visibility: SessionVisibility,
        *,
        actor: VisibilityActor,
        reason: str | None = None,
        cause: VisibilityCause | None = None,
    ) -> VisibilityChanged | None:
        """Save the move and its event line, saying who moved the session and, coming forward, why.

        A move to where the session already is changes nothing, unless it comes forward with a reason or a cause:
        that is a call for the user's attention even in the foreground, and it takes the move over from whoever
        made the last one. Returns what an open chat is told, None when nothing moved.
        """
        if state.visibility == visibility and not (visibility == "foreground" and (reason or cause)):
            return None
        state.visibility = visibility
        state.latest_move = VisibilityMove(actor=actor, reason=reason, cause=cause)
        self._session_mgr.save_state(state)
        now = datetime.now(tz=UTC)
        event = {
            "role": "visibility",
            "visibility": visibility,
            "actor": actor,
            "reason": reason,
            "cause": cause,
            "timestamp": now.isoformat(),
        }
        event_index = self._session_mgr.append_events(state.session_id, [event])
        return VisibilityChanged(
            visibility=visibility, actor=actor, reason=reason, cause=cause, timestamp=now, event_index=event_index
        )

    async def request_opened(self, active: ActiveSession) -> None:
        """A request now waits on the user: an attended background session comes forward. Unattended sessions never
        get here, they deny instead."""
        if active.state.visibility == "background":
            await self.set_visibility(active.state.session_id, "foreground", actor="system", cause="needs_approval")

    async def requests_closed(self, active: ActiveSession) -> None:
        """Once nothing waits on the user, carapace sends back what it brought forward, unless the user or the agent
        moved the session since. Only here, not on every request: a session the user sent back while requests wait
        stays back when one of them is answered."""
        if not _awaits_user(active) and active.state.latest_move == _SYSTEM_FORWARD:
            await self.set_visibility(active.state.session_id, "background", actor="system")

    async def set_title(self, session_id: str, title: str) -> None:
        active = self._active.get(session_id)
        state = active.state if active is not None else self._session_mgr.load_state(session_id)
        if state is None:
            raise KeyError(session_id)
        state.title = title
        self._session_mgr.save_state(state)
        if active is not None:
            await self._broadcast(active, "on_title_update", title)

    async def generate_session_title(self, session_id: str) -> str:
        """Title the session from its conversation; empty when there is nothing to title yet or generation failed."""
        active = self._ensure_active(session_id)
        return await self._generate_title(active, list(self._session_mgr.load_events(session_id)))

    async def compact(self, session_id: str, *, focus: str | None = None) -> CompactionReport:
        active = self._ensure_active(session_id)
        with self._rewriting_history(active):
            return await self.run_compaction(active, focus=focus)

    async def uncompact(self, session_id: str) -> UncompactionReport:
        active = self._ensure_active(session_id)
        with self._rewriting_history(active):
            return await self.run_uncompaction(active)

    @contextlib.contextmanager
    def _rewriting_history(self, active: ActiveSession) -> Generator[None]:
        """Claim the session while its history is rewritten, so no turn, retry or reset starts on the old one."""
        self._assert_idle_and_unarchived(active)
        marked_before = {m.id: m.send_now for m in self._session_mgr.load_queue(active.state.session_id)}
        active.rewriting_history = True
        try:
            yield
        finally:
            active.rewriting_history = False
            # What was sent meanwhile waited for the new history. A queue a failed turn stalled before only
            # starts again on an action of the user's meanwhile (a send or a send now), as an idle send or send
            # now takes it along; runs alone never restart it.
            queue = self._session_mgr.load_queue(active.state.session_id)
            sent = [m for m in queue if m.id not in marked_before and m.trigger is None]
            sent_now = [m for m in queue if m.send_now and not marked_before.get(m.id, False)]
            if not marked_before or sent or sent_now:
                self._flush_queue(active)

    def _completed_event_turns(self, events: list[dict[str, Any]]) -> list[CompletedEventTurn]:
        return completed_event_turns(events)

    def _completed_model_turn_end_indexes(self, messages: list[ModelMessage]) -> list[int]:
        return completed_model_turn_end_indexes(messages)

    def _is_terminal_history_message(self, message: ModelMessage) -> bool:
        return is_terminal_history_message(message)

    def _history_for_completed_turn_count(self, messages: list[ModelMessage], turn_count: int) -> list[ModelMessage]:
        return history_for_completed_turn_count(messages, turn_count)

    def _normalize_unattended_output_history(self, messages: list[ModelMessage]) -> list[ModelMessage]:
        return normalize_unattended_output_history(messages)

    def _task_output_text(self, part: ToolCallPart) -> str | None:
        return task_output_text(part)

    def _compacted_history_and_tree_for_events(
        self, session_id: str, truncated_events: list[dict[str, Any]], history: list[ModelMessage]
    ) -> tuple[list[ModelMessage], SessionCompaction]:
        """Fold-aware slice of *history* + matching compaction tree for a truncated event prefix.

        Folds collapse old turns, so the model-history turn count diverges from the event-turn
        count. Slice via the surviving ``folded_into`` annotations instead, and trim the tree so no
        fold node survives without its turns (and a fork never inherits fold messages without a tree).
        A fold whose turns survive only in part stays whole: it may summarize a little beyond the cut.
        """
        survival = fold_survival_for_events(truncated_events)
        fold_ids = survival.fold_ids
        full_tree = self._session_mgr.load_compaction(session_id)
        tree = trim_compaction_tree(full_tree, fold_ids)
        if fold_ids and full_tree.nodes and fold_ids[-1] != full_tree.nodes[-1].id:
            # Cut inside the folded region: the history only holds the newest (rolled-up) summary, so
            # fall back to the newest one that existed at the cut. Every kept turn is folded into it.
            return [make_fold_message(tree.nodes[-1].summary)], tree
        turn_count = len(self._completed_event_turns(truncated_events))
        tail_turns = turn_count - survival.folded_turns

        # Guard against a desynced source: if the model history holds fewer completed turns than the
        # event transcript, the slice silently truncates and the copy/reset loses real turns. That is
        # a data-integrity anomaly (the two stores should track each other) — surface it loudly rather
        # than shipping a quietly-truncated history.
        _lead, rest = split_lead_folds(history)
        available_tail = len(completed_model_turn_end_indexes(rest))
        if tail_turns > available_tail:
            logger.warning(
                f"Session {session_id}: model history has fewer completed turns than its events "
                f"(need {tail_turns} verbatim, have {available_tail}); fork/reset will truncate to "
                f"the available turns — history is out of sync with the event transcript."
            )

        if not fold_ids:
            return self._history_for_completed_turn_count(rest, tail_turns), tree
        return slice_compacted_history(history, tail_turns=tail_turns, keep_split_turn=survival.split_turn), tree

    def _first_user_event_index(self, events: list[dict[str, Any]], *, start: int) -> int | None:
        """Index of the first user event at or after *start* (a turn's prompt)."""
        return next((index for index in range(start, len(events)) if is_user_message_event(events[index])), None)

    def _sliced_transcript_for_event_cut(
        self, session_id: str, events: list[dict[str, Any]], cut_index: int
    ) -> tuple[list[dict[str, Any]], list[ModelMessage], SessionCompaction] | None:
        """Event-granular slice for reset/fork: keep the transcript through *cut_index* inclusive.

        Cuts land on a user prompt, an assistant answer (final or intermediate ``partial``), or the
        error that ended a turn. A turn-terminal cut is a turn boundary and reuses the fold-aware
        turn slice. A mid-turn cut (partial assistant, or a user prompt to rewind to) keeps the
        compacted older turns and rebuilds the *cut turn* from its events. When a step fold reached
        into the cut turn, its folded part stays represented by the summary and only the rest is rebuilt.
        """
        events = self._truncate_incomplete_events(events)
        if not 0 <= cut_index < len(events):
            return None
        cut_event = events[cut_index]
        role = cut_event.get("role")
        if role not in {"user", "assistant", "error"}:
            return None

        prefix = events[: cut_index + 1]
        history = self._truncate_incomplete_model_history(self._session_mgr.load_history(session_id))

        if is_turn_terminal_event(cut_event):
            sliced, tree = self._compacted_history_and_tree_for_events(session_id, prefix, history)
            return prefix, sliced, tree

        completed = self._completed_event_turns(prefix)
        head_end = completed[-1].end_event_index + 1 if completed else 0
        turn_start = self._first_user_event_index(prefix, start=head_end)
        if turn_start is not None:
            # The cut turn is rebuilt from its events, without the provider's compaction part: drop its marker.
            prefix = prefix[:turn_start] + [e for e in prefix[turn_start:] if e.get("role") != "compaction"]
        if turn_start is not None and (
            folded := history_for_folded_cut_turn(
                self._session_mgr.load_compaction(session_id), events[:head_end], prefix[turn_start:]
            )
        ):
            return prefix, *folded
        head_history, tree = self._compacted_history_and_tree_for_events(session_id, events[:head_end], history)
        if turn_start is None:
            return prefix, head_history, tree
        tail_history = rebuild_model_history_from_events(prefix[turn_start : cut_index + 1])
        return prefix, head_history + tail_history, tree

    def _save_rewound_transcript(
        self,
        active: ActiveSession,
        events: list[dict[str, Any]],
        history: list[ModelMessage],
        tree: SessionCompaction,
    ) -> None:
        session_id = active.state.session_id
        removed_events = self._session_mgr.load_events(session_id)[len(events) :]
        self._session_mgr.save_events(session_id, events)
        self._session_mgr.save_history(session_id, history)
        self._session_mgr.save_compaction(session_id, tree)
        self._session_mgr.clear_llm_request_state(session_id)
        active.llm_request_state = None
        active.llm_request_thinking.clear()
        self._trim_fork_origin(active.state, len(events))
        # The sentinel keeps its state across a rewind; it just learns about it with its next evaluation.
        assert active.security is not None
        active.security.append(_rewind_entry(events, removed_events))

    def _trim_fork_origin(self, state: SessionState, event_count: int) -> None:
        """Rewinding a fork into its inherited events makes what follows its own, not the source's."""
        fork = state.forked_from
        if fork is None or fork.event_count <= event_count:
            return
        state.forked_from = fork.model_copy(update={"event_count": event_count})
        self._session_mgr.save_state(state)

    def _rewrite_session_transcript(self, active: ActiveSession, events: list[dict[str, Any]]) -> None:
        session_id = active.state.session_id
        truncated_events = self._truncate_incomplete_events(events)
        history = self._truncate_incomplete_model_history(self._session_mgr.load_history(session_id))
        truncated_history, tree = self._compacted_history_and_tree_for_events(session_id, truncated_events, history)
        self._save_rewound_transcript(active, truncated_events, truncated_history, tree)

    async def _generate_title(
        self,
        active: ActiveSession,
        events: list[dict[str, Any]],
        *,
        track_activity: bool = True,
        previous_title: str | None = None,
    ) -> str:
        session_id = active.state.session_id
        try:
            async with self._llm_semaphore:
                with self.llm_request_recording(active, track_activity=track_activity):
                    self._assert_llm_budget_available(active)
                    title_model = self.model_id(active, "title")
                    title = await generate_title(
                        events,
                        previous_title=previous_title,
                        model=self._resolve_model_entry(title_model),
                        usage_tracker=active.usage_tracker,
                        before_llm_call=lambda: self._assert_llm_budget_available(active),
                        model_factory=self._model_factory,
                        user=active.owner,
                        model_settings=self._resolve_model_settings(title_model),
                        usage_limits=self._remaining_aux_usage_limits(active),
                    )
            if title:
                active.state.title = title
                self._session_mgr.save_state(active.state)
                await self._broadcast(active, "on_title_update", title, self._turn_usage_payload(active))
                return title
        except Exception as exc:
            logger.warning(f"Title generation failed for {session_id}: {exc}")
        return ""

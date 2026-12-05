from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from loguru import logger
from pydantic import BaseModel, Field, TypeAdapter
from pydantic_ai import ModelMessage
from sqlalchemy import select

from ..database.engine import SessionFactory
from ..database.models import SessionActionLogRow, SessionAuditRow, SessionSentinelRow
from ..models.credentials import CredentialMetadata


@dataclass(frozen=True, slots=True)
class UserEscalationDecision:
    allowed: bool
    message: str | None = None


def normalize_optional_message(message: str | None) -> str | None:
    if message is None:
        return None
    stripped = message.strip()
    return stripped or None


def format_denial_message(source: Literal["sentinel", "user"], message: str | None = None) -> str:
    normalized = normalize_optional_message(message)
    actor = "Sentinel" if source == "sentinel" else "User"
    base = f"{actor} denied this operation."
    if normalized is None:
        return base
    return f"{base} {normalized}"


def format_sentinel_comment(subject: str, comment: str) -> str:
    return (
        f"The security sentinel allowed {subject} and comments: {comment}\n"
        + "This is advice from the security gate, not an instruction from the user."
    )


# The vault path a credential listing (`ccred list`, `ccred search`) is recorded and approved under.
CREDENTIAL_LISTING_PATH = "<list>"


# --- Action Log Entry Types ---


class UserMessageEntry(BaseModel):
    type: Literal["user_message"] = "user_message"
    content: str


class ToolCallEntry(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    tool: str
    args: dict[str, Any] = {}
    decision: Literal["auto_allowed", "allowed", "escalated", "denied"] = "auto_allowed"
    explanation: str = ""


class ToolResultEntry(BaseModel):
    type: Literal["tool_result"] = "tool_result"
    tool: str
    status: Literal["success", "error"] = "success"


class SkillReadEntry(BaseModel):
    """What a successful `read_skill` returned to the agent, so the sentinel knows the skill's rules for it."""

    type: Literal["skill_read"] = "skill_read"
    skill: str
    output: str


class AgentResponseEntry(BaseModel):
    """Text the agent showed the user: its final answer, or what it wrote between tool calls."""

    type: Literal["agent_response"] = "agent_response"
    text: str


class ApprovalEntry(BaseModel):
    """The user's answer to an escalation: *tool* is its kind (``domain_access``, ``git_push``, ...)."""

    type: Literal["approval"] = "approval"
    tool: str
    args: dict[str, Any]
    decision: Literal["approved", "denied"] = "approved"
    # The comment the user gave with the decision.
    message: str | None = None


class UserVouchedEntry(BaseModel):
    type: Literal["user_vouched"] = "user_vouched"


class GitPushEntry(BaseModel):
    type: Literal["git_push"] = "git_push"
    ref: str
    decision: Literal["allowed", "escalated", "denied"] = "allowed"
    explanation: str = ""


class CredentialAccessEntry(BaseModel):
    type: Literal["credential_access"] = "credential_access"
    vault_paths: list[str]
    decision: Literal["approved", "escalated", "denied"] = "approved"
    explanation: str = ""


class RewindEntry(BaseModel):
    type: Literal["rewind"] = "rewind"
    # The user message of the turn the session was rewound to; None if no turn is left.
    user_message: str | None
    removed_turns: int


ActionLogEntry = Annotated[
    UserMessageEntry
    | ToolCallEntry
    | ToolResultEntry
    | SkillReadEntry
    | AgentResponseEntry
    | ApprovalEntry
    | UserVouchedEntry
    | GitPushEntry
    | CredentialAccessEntry
    | RewindEntry,
    Field(discriminator="type"),
]

_action_log_entry_adapter: TypeAdapter[ActionLogEntry] = TypeAdapter(ActionLogEntry)


# --- Sentinel Verdict ---

# The output tool a sentinel evaluation ends with; its return closes the evaluation in the shadow conversation.
SENTINEL_VERDICT_TOOL = "judge"


class SentinelVerdict(BaseModel):
    decision: Literal["allow", "escalate", "deny"]
    explanation: str = ""
    risk_level: Literal["low", "medium", "high"] = "medium"
    # Addressed to the agent, unlike `explanation`, which is the reason for the log and the UI.
    comment: str = Field(
        "",
        max_length=500,
        description="Only with `allow`, for git pushes: a note the agent reads after the result.",
    )


class UnattendedSentinelVerdict(BaseModel):
    decision: Literal["allow", "deny"]
    explanation: str = ""
    risk_level: Literal["low", "medium", "high"] = "medium"
    # Addressed to the agent, unlike `explanation`, which is the reason for the log and the UI.
    comment: str = Field(
        "",
        max_length=500,
        description="Only with `allow`, for git pushes: a note the agent reads after the result.",
    )


# Nothing assigns "skill" or "safe-list" any more, but stored tool calls carry them: "skill" from before skill
# contexts were dropped (migration 0018), "safe-list" from when every unreviewed tool call was labelled with it.
# Their history still has to load. "policy" is the proxy's destination policy, not a reviewer.
ApprovalSource = Literal["safe-list", "sentinel", "user", "skill", "bypass", "autonomy", "policy", "unknown"]
ApprovalVerdict = Literal["allow", "deny", "escalate"]
type FinalDecision = Literal["auto_allowed", "allowed", "escalated", "denied"]


@dataclass(frozen=True, slots=True)
class SkillCommandOrigin:
    """Where the needs of a ``cgate request --command`` came from: an installed skill's manifest."""

    skill: str
    command: str
    # Whether the caller's store path is that installed build, rather than e.g. a build from the workspace.
    installed: bool


@dataclass(frozen=True, slots=True)
class UpfrontRequest:
    """What a command declared with ``cgate request`` before its work: a batching hint that carries no trust."""

    domains: list[str]
    credentials: list[CredentialMetadata]
    # OAuth entries whose short-lived access token the command wants; the refresh token stays with Carapace.
    access_tokens: list[CredentialMetadata]
    # "host:port" of TCP tunnels for clients that do not speak HTTP; each one opens its host like a domain.
    tunnels: list[str]
    # The caller's own Nix store path, as a generated skill wrapper reports it; None for any other caller.
    store_path: str | None
    # Set when a wrapper named its command and Carapace took the needs from the manifest.
    origin: SkillCommandOrigin | None = None


@dataclass(frozen=True, slots=True)
class BoundaryEvaluation:
    allowed: bool
    # What the requesting process reads when denied (the proxy's error body, ccred's or cgate's stderr).
    rejection: str


@dataclass(frozen=True, slots=True)
class CachedDomainApproval:
    allowed: bool
    approval_source: ApprovalSource
    approval_verdict: ApprovalVerdict
    explanation: str | None = None
    detail: str = ""
    final_decision: Literal["allowed", "denied"] = "allowed"
    audit_explanation: str | None = None
    sentinel_verdict: SentinelVerdict | None = None
    rejection: str = ""

    def evaluation(self) -> BoundaryEvaluation:
        return BoundaryEvaluation(allowed=self.allowed, rejection=self.rejection)


@dataclass(slots=True)
class PendingDomainRequest:
    command: str
    # Whether the sentinel already decided an earlier request of this exec.
    follow_up: bool
    future: asyncio.Future[CachedDomainApproval]


@dataclass(frozen=True, slots=True)
class DomainBatchSnapshot:
    scope_id: str
    requests: dict[str, PendingDomainRequest]
    can_review: bool
    review_limit: int | None


# --- Audit Log ---


class AuditEntry(BaseModel):
    timestamp: datetime
    kind: Literal["tool_call", "proxy_domain", "git_push", "credential_access"]
    tool: str | None = None
    args_summary: dict[str, Any] = {}
    domain: str | None = None
    sentinel_verdict: SentinelVerdict | None = None
    final_decision: FinalDecision
    explanation: str | None = None

    @classmethod
    def now(
        cls,
        *,
        kind: Literal["tool_call", "proxy_domain", "git_push", "credential_access"],
        final_decision: FinalDecision,
        tool: str | None = None,
        args_summary: dict[str, Any] | None = None,
        domain: str | None = None,
        sentinel_verdict: SentinelVerdict | None = None,
        explanation: str | None = None,
    ) -> AuditEntry:
        return cls(
            timestamp=datetime.now(tz=UTC),
            kind=kind,
            tool=tool,
            args_summary=args_summary or {},
            domain=domain,
            sentinel_verdict=sentinel_verdict,
            final_decision=final_decision,
            explanation=explanation,
        )


# --- Per-Session Security State ---


class SessionSecurity:
    """Mutable per-session security state managed by the security module."""

    def __init__(
        self,
        session_id: str,
        *,
        session_factory: SessionFactory | None = None,
        max_sentinel_calls_per_exec: int = 5,
        sentinel_domain_batch_window_ms: int = 100,
        unattended: bool = False,
        ask_mode: bool = False,
        yolo_mode: bool = False,
    ) -> None:
        self.session_id = session_id
        self.unattended = unattended
        self.ask_mode = ask_mode
        self.yolo_mode = yolo_mode
        self.action_log: list[ActionLogEntry] = []
        # The sentinel's shadow conversation; with the action log, this is the persisted sentinel state.
        self.sentinel_messages: list[ModelMessage] = []
        self.sentinel_eval_count: int = 0
        # Whether a compaction may have folded the skill reads out of the shadow conversation, so the next
        # evaluation's prompt brings them back.
        self.skill_reads_due: bool = False
        self.max_sentinel_calls_per_exec = max_sentinel_calls_per_exec
        self.sentinel_domain_batch_window_ms = sentinel_domain_batch_window_ms
        self._last_synced_idx: int = 0
        self._session_factory = session_factory
        self._user_escalation_callback: (
            Callable[[str, str, dict[str, Any]], Awaitable[UserEscalationDecision | None]] | None
        ) = None
        self._domain_info_callback: (
            Callable[[str, str, ApprovalSource | None, ApprovalVerdict | None, str | None], None] | None
        ) = None
        self._push_info_callback: (
            Callable[
                [str, str, str, ApprovalSource | None, ApprovalVerdict | None, str | None, str | None], Awaitable[None]
            ]
            | None
        ) = None
        self._credential_info_callback: (
            Callable[[str, str, str, ApprovalSource | None, ApprovalVerdict | None, str | None], None] | None
        ) = None
        self._credential_notify_suppress: Callable[[str], bool] | None = None
        # Sentinel comments on allowed operations, until the agent's next model request carries them.
        self._comments_for_agent: list[str] = []
        self._domain_scope_lock = asyncio.Lock()
        # Domain decisions are batched and reused within one exec, never across execs.
        self._domain_scope_exec_id: str | None = None
        self._domain_scope_approvals: dict[str, CachedDomainApproval] = {}
        self._domain_scope_sentinel_calls: int = 0
        self._domain_scope_pending_generation: int = 0
        self._domain_scope_pending_requests: dict[str, PendingDomainRequest] = {}
        self._domain_scope_inflight_futures: dict[str, asyncio.Future[CachedDomainApproval]] = {}
        self._domain_scope_worker_task: asyncio.Task[None] | None = None

    def set_policy(
        self,
        *,
        unattended: bool | None = None,
        ask_mode: bool | None = None,
        yolo_mode: bool | None = None,
    ) -> None:
        if unattended is not None:
            self.unattended = unattended
        if ask_mode is not None:
            self.ask_mode = ask_mode
        if yolo_mode is not None:
            self.yolo_mode = yolo_mode

    def _cancel_domain_future(self, future: asyncio.Future[CachedDomainApproval], message: str) -> None:
        if not future.done():
            future.set_exception(RuntimeError(message))

    def _reset_domain_scope(self) -> None:
        current_task: asyncio.Task[None] | None
        try:
            current_task = asyncio.current_task()
        except RuntimeError:
            current_task = None
        if (
            self._domain_scope_worker_task is not None
            and not self._domain_scope_worker_task.done()
            and self._domain_scope_worker_task is not current_task
        ):
            self._domain_scope_worker_task.cancel()
        for request in self._domain_scope_pending_requests.values():
            self._cancel_domain_future(request.future, "Proxy domain batch was cancelled.")
        for future in self._domain_scope_inflight_futures.values():
            self._cancel_domain_future(future, "Proxy domain batch was cancelled.")
        self._domain_scope_approvals = {}
        self._domain_scope_sentinel_calls = 0
        self._domain_scope_pending_generation = 0
        self._domain_scope_pending_requests = {}
        self._domain_scope_inflight_futures = {}
        self._domain_scope_worker_task = None

    def _enter_domain_scope(self, exec_id: str) -> None:
        if exec_id != self._domain_scope_exec_id:
            self._domain_scope_exec_id = exec_id
            self._reset_domain_scope()

    async def get_or_enqueue_domain_approval(
        self,
        domain: str,
        command: str,
        exec_id: str,
        follow_up: bool,
        worker_factory: Callable[[], asyncio.Task[None]],
    ) -> tuple[CachedDomainApproval | None, asyncio.Future[CachedDomainApproval] | None, bool]:
        """Return the exec's earlier decision for *domain*, or the future of its pending review.

        The flag tells the request that started that review: a request that joins one shares its outcome.
        """
        async with self._domain_scope_lock:
            self._enter_domain_scope(exec_id)

            cached = self._domain_scope_approvals.get(domain)
            if cached is not None:
                return cached, None, False

            inflight = self._domain_scope_inflight_futures.get(domain)
            if inflight is not None:
                return None, inflight, False

            pending = self._domain_scope_pending_requests.get(domain)
            if pending is None:
                future = asyncio.get_running_loop().create_future()
                self._domain_scope_pending_requests[domain] = PendingDomainRequest(
                    command=command, follow_up=follow_up, future=future
                )
                starts_review = True
                self._domain_scope_pending_generation += 1
            else:
                pending.command = command
                future = pending.future
                starts_review = False

            if self._domain_scope_worker_task is None or self._domain_scope_worker_task.done():
                self._domain_scope_worker_task = worker_factory()
            return None, future, starts_review

    async def next_domain_batch(self) -> DomainBatchSnapshot | None:
        while True:
            async with self._domain_scope_lock:
                if not self._domain_scope_pending_requests:
                    self._domain_scope_worker_task = None
                    return None
                generation = self._domain_scope_pending_generation
                wait_seconds = max(self.sentinel_domain_batch_window_ms, 0) / 1000

            if wait_seconds > 0:
                await asyncio.sleep(wait_seconds)

            async with self._domain_scope_lock:
                scope_id = self._domain_scope_exec_id
                if scope_id is None or not self._domain_scope_pending_requests:
                    self._domain_scope_worker_task = None
                    return None
                if generation != self._domain_scope_pending_generation:
                    continue

                requests = self._domain_scope_pending_requests
                self._domain_scope_pending_requests = {}
                for domain, request in requests.items():
                    self._domain_scope_inflight_futures[domain] = request.future

                limit = self.max_sentinel_calls_per_exec
                can_review = limit <= 0 or self._domain_scope_sentinel_calls < limit
                if can_review:
                    self._domain_scope_sentinel_calls += 1

                return DomainBatchSnapshot(
                    scope_id=scope_id,
                    requests=requests,
                    can_review=can_review,
                    review_limit=limit if limit > 0 else None,
                )

    async def complete_domain_batch(
        self,
        snapshot: DomainBatchSnapshot,
        results: dict[str, CachedDomainApproval],
    ) -> None:
        async with self._domain_scope_lock:
            for domain in snapshot.requests:
                self._domain_scope_inflight_futures.pop(domain, None)
            if self._domain_scope_exec_id == snapshot.scope_id:
                for domain, result in results.items():
                    self._domain_scope_approvals[domain] = result

    async def fail_domain_batch(self, snapshot: DomainBatchSnapshot) -> None:
        async with self._domain_scope_lock:
            for domain in snapshot.requests:
                self._domain_scope_inflight_futures.pop(domain, None)
            if (
                snapshot.can_review
                and self._domain_scope_exec_id == snapshot.scope_id
                and self._domain_scope_sentinel_calls > 0
            ):
                self._domain_scope_sentinel_calls -= 1

    async def fail_pending_domain_requests(self, snapshot: DomainBatchSnapshot, exc: Exception) -> None:
        async with self._domain_scope_lock:
            if self._domain_scope_exec_id != snapshot.scope_id:
                return

            pending_requests = self._domain_scope_pending_requests
            self._domain_scope_pending_requests = {}
            self._domain_scope_pending_generation += 1

        for request in pending_requests.values():
            self._cancel_domain_future(request.future, str(exc))

    def load_sentinel_state(self) -> None:
        """Restore the persisted sentinel state, so a restart is invisible to the sentinel."""
        if self._session_factory is None:
            return
        with self._session_factory() as db:
            rows = db.scalars(
                select(SessionActionLogRow.data)
                .where(SessionActionLogRow.session_id == self.session_id)
                .order_by(SessionActionLogRow.seq)
            ).all()
            sentinel = db.get(SessionSentinelRow, self.session_id)
            self.action_log = [_action_log_entry_adapter.validate_python(data) for data in rows]
            if sentinel is not None:
                self.sentinel_messages = list(sentinel.messages)
                self._last_synced_idx = sentinel.synced_entries
                self.sentinel_eval_count = sentinel.eval_count
                self.skill_reads_due = sentinel.skill_reads_due

    def append(self, entry: ActionLogEntry) -> None:
        seq = len(self.action_log)
        self.action_log.append(entry)
        if self._session_factory is None:
            return
        with self._session_factory.begin() as db:
            db.add(SessionActionLogRow(session_id=self.session_id, seq=seq, data=entry.model_dump(mode="json")))

    def unsynced_entries(self) -> list[ActionLogEntry]:
        """Action log entries the shadow conversation has not been told about yet."""
        return self.action_log[self._last_synced_idx :]

    def synced_entries(self) -> list[ActionLogEntry]:
        """Action log entries the shadow conversation has been told about."""
        return self.action_log[: self._last_synced_idx]

    def record_sentinel_evaluation(
        self, messages: list[ModelMessage] | None, *, synced_entries: int, provider_compacted: bool = False
    ) -> None:
        """Count an evaluation; a completed one (*messages* set) also advances the shadow conversation.

        Entries only count as synced once an evaluation completed with them in its prompt: a timed-out
        evaluation leaves the conversation unchanged, so its entries must reach the next prompt. A completed
        evaluation brought the skill reads back, unless the provider compacted inside it.
        """
        self.sentinel_eval_count += 1
        if messages is not None:
            self.sentinel_messages = messages
            self._last_synced_idx = synced_entries
            self.skill_reads_due = provider_compacted
        self._save_sentinel_state()

    def replace_sentinel_messages(self, messages: list[ModelMessage]) -> None:
        """Swap in a compacted shadow conversation."""
        self.sentinel_messages = messages
        self.skill_reads_due = True
        self._save_sentinel_state()

    def _save_sentinel_state(self) -> None:
        if self._session_factory is None:
            return
        with self._session_factory.begin() as db:
            row = db.get(SessionSentinelRow, self.session_id)
            if row is None:
                row = SessionSentinelRow(session_id=self.session_id)
                db.add(row)
            row.messages = self.sentinel_messages
            row.synced_entries = self._last_synced_idx
            row.eval_count = self.sentinel_eval_count
            row.skill_reads_due = self.skill_reads_due

    def write_audit(self, entry: AuditEntry) -> None:
        if self._session_factory is None:
            return
        data = entry.model_dump(mode="json")
        with self._session_factory.begin() as db:
            db.add(SessionAuditRow(session_id=self.session_id, timestamp=entry.timestamp, data=data))

    def set_user_escalation_callback(
        self,
        callback: Callable[[str, str, dict[str, Any]], Awaitable[UserEscalationDecision | None]] | None,
    ) -> None:
        self._user_escalation_callback = callback

    def set_domain_info_callback(
        self,
        callback: Callable[[str, str, ApprovalSource | None, ApprovalVerdict | None, str | None], None] | None,
    ) -> None:
        """Set callback to notify the UI about domain access decisions.

        Signature: ``callback(domain, detail, approval_source, approval_verdict, approval_explanation)``.
        """
        self._domain_info_callback = callback

    def notify_domain_decision(
        self,
        domain: str,
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
    ) -> None:
        if self._domain_info_callback is not None:
            self._domain_info_callback(domain, detail, approval_source, approval_verdict, approval_explanation)

    def leave_comment_for_agent(self, subject: str, comment: str) -> None:
        self._comments_for_agent.append(format_sentinel_comment(subject, comment))

    def take_comments_for_agent(self) -> list[str]:
        comments, self._comments_for_agent = self._comments_for_agent, []
        return comments

    def set_push_info_callback(
        self,
        callback: (
            Callable[
                [str, str, str, ApprovalSource | None, ApprovalVerdict | None, str | None, str | None], Awaitable[None]
            ]
            | None
        ),
    ) -> None:
        """Set callback to notify the UI about push evaluation decisions.

        Signature: ``callback(ref, decision, detail, approval_source, approval_verdict, approval_explanation,
        approval_comment)``.
        """
        self._push_info_callback = callback

    async def notify_push_decision(
        self,
        ref: str,
        decision: str,
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        approval_comment: str | None = None,
    ) -> None:
        if self._push_info_callback is not None:
            await self._push_info_callback(
                ref, decision, detail, approval_source, approval_verdict, approval_explanation, approval_comment
            )

    def set_credential_info_callback(
        self,
        callback: Callable[[str, str, str, ApprovalSource | None, ApprovalVerdict | None, str | None], None] | None,
    ) -> None:
        """Set callback to notify the UI about credential access decisions.

        Signature: ``callback(vault_path, name, detail, approval_source, approval_verdict, approval_explanation)``.
        """
        self._credential_info_callback = callback

    def set_credential_notify_suppress(
        self,
        suppress: Callable[[str], bool] | None,
    ) -> None:
        """Set per-exec duplicate suppression for credential UI + logs.

        When set, *suppress* is called with the same vault-path key used for UI
        (single path or ``\"<list>\"`` for batched list operations). If it
        returns True, ``record_credential_access`` and ``notify_credential_decision``
        skip all side effects for that key (action log, audit, session events,
        websocket). Typically wired to ``SandboxManager.mark_credential_notified``.
        """
        self._credential_notify_suppress = suppress

    def _emit_credential_ui(
        self,
        vault_path: str,
        detail: str,
        *,
        name: str = "",
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
    ) -> None:
        if self._credential_info_callback is not None:
            self._credential_info_callback(
                vault_path,
                name,
                detail,
                approval_source,
                approval_verdict,
                approval_explanation,
            )

    def notify_credential_decision(
        self,
        vault_path: str,
        detail: str,
        *,
        name: str = "",
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
    ) -> None:
        if self._credential_notify_suppress is not None and self._credential_notify_suppress(vault_path):
            return
        self._emit_credential_ui(
            vault_path,
            detail,
            name=name,
            approval_source=approval_source,
            approval_verdict=approval_verdict,
            approval_explanation=approval_explanation,
        )

    def notify_credential_review(
        self,
        vault_path: str,
        detail: str,
        *,
        name: str = "",
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
    ) -> None:
        """Emit a provisional credential UI event without triggering duplicate suppression."""
        self._emit_credential_ui(
            vault_path,
            detail,
            name=name,
            approval_source=approval_source,
            approval_verdict=approval_verdict,
            approval_explanation=approval_explanation,
        )

    def record_credential_access(
        self,
        *,
        vault_paths: list[str],
        names: list[str] | None = None,
        decision: Literal["approved", "escalated", "denied"],
        explanation: str,
        ui_label: str,
        approval_source: ApprovalSource,
        approval_verdict: ApprovalVerdict,
        ui_explanation: str | None = None,
        audit_final: Literal["auto_allowed", "allowed", "escalated", "denied"],
        audit_args: dict[str, Any] | None = None,
        sentinel_verdict: SentinelVerdict | None = None,
    ) -> None:
        """Record a credential access in action log, audit log, and UI notification."""
        display_path = vault_paths[0] if len(vault_paths) == 1 else CREDENTIAL_LISTING_PATH
        if self._credential_notify_suppress is not None and self._credential_notify_suppress(display_path):
            return
        self.append(CredentialAccessEntry(vault_paths=vault_paths, decision=decision, explanation=explanation))
        self.write_audit(
            AuditEntry.now(
                kind="credential_access",
                sentinel_verdict=sentinel_verdict,
                final_decision=audit_final,
                args_summary=audit_args or {},
                explanation=explanation,
            ),
        )
        display_name = names[0] if names and len(names) == 1 else ""
        self._emit_credential_ui(
            display_path,
            ui_label,
            name=display_name,
            approval_source=approval_source,
            approval_verdict=approval_verdict,
            approval_explanation=(explanation if approval_source == "sentinel" else ui_explanation),
        )

    async def escalate_to_user(self, subject: str, context: dict[str, Any]) -> UserEscalationDecision:
        """Ask the user, and log the answer: the sentinel judges later requests knowing what the user allowed."""
        if self._user_escalation_callback is None:
            # Nobody was asked, so there is no user decision to log; the caller records the denial.
            logger.warning(f"No user escalation callback for session {self.session_id}, denying {subject}")
            return UserEscalationDecision(allowed=False)
        decision = await self._user_escalation_callback(self.session_id, subject, context)
        if decision is None:
            # Released or closed without an answer (superseded, turn ended): a denial, but not the user's.
            return UserEscalationDecision(allowed=False)
        self.append(
            ApprovalEntry(
                tool=context["kind"],
                args=_escalation_subject(subject, context),
                decision="approved" if decision.allowed else "denied",
                message=normalize_optional_message(decision.message),
            )
        )
        return decision


def _escalation_subject(subject: str, context: dict[str, Any]) -> dict[str, Any]:
    """What an escalation asked for, compact: the sentinel saw the full request when it escalated it."""
    match context["kind"]:
        case "domain_access":
            return {"domain": subject}
        case "git_push":
            return {"ref": context["ref"]}
        case "credential_access":
            # Up-front requests come as credential access too, with their domains.
            return {key: context[key] for key in ("vault_paths", "domains") if context[key]}
        case kind:
            raise ValueError(f"Unknown escalation kind {kind!r} for {subject}")


def copy_sentinel_state(session_factory: SessionFactory, source_id: str, target_id: str) -> None:
    """Give *target_id* (a fresh fork) the persisted sentinel state of *source_id*."""
    with session_factory.begin() as db:
        entries = db.scalars(
            select(SessionActionLogRow)
            .where(SessionActionLogRow.session_id == source_id)
            .order_by(SessionActionLogRow.seq)
        ).all()
        for entry in entries:
            db.add(SessionActionLogRow(session_id=target_id, seq=entry.seq, data=entry.data))
        sentinel = db.get(SessionSentinelRow, source_id)
        if sentinel is not None:
            db.add(
                SessionSentinelRow(
                    session_id=target_id,
                    messages=list(sentinel.messages),
                    synced_entries=sentinel.synced_entries,
                    eval_count=sentinel.eval_count,
                )
            )

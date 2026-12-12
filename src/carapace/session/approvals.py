"""Security approval callbacks and tool-call event recording for SessionEngine."""

from __future__ import annotations

import asyncio
import secrets
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from loguru import logger
from pydantic_ai.exceptions import UsageLimitExceeded

from .. import security as security_mod
from ..models.git import LeftOutPaths
from ..models.tooling import normalize_tool_call_args
from ..notifications.router import NotificationRouter, build_escalation_notification_id
from ..sandbox.exec_flow import ExecEndCallback
from ..sandbox.exec_scope import RunningExec
from ..sandbox.manager import SandboxManager
from ..security.context import (
    ApprovalSource,
    ApprovalVerdict,
    BoundaryEvaluation,
    SessionSecurity,
    UserEscalationDecision,
    escalation_subject_for_agent,
    format_unanswered_notice,
    normalize_optional_message,
)
from ..security.sentinel import Sentinel
from ..spans import span
from ..usage import SessionBudgetExceededError
from ..ws_models import EscalationResponse
from .manager import SessionManager
from .open_approvals import EXEC_ENDED_MESSAGE, WAITER_CANCELLED_MESSAGE, closing_events_for_open_escalations
from .types import ActiveSession

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from pydantic_ai.usage import UsageLimits


# A git push escalation is an approval like a tool call's; the timeline has no reason of its own for it.
_WAIT_REASONS = {"domain_access": "domain", "credential_access": "credential", "git_push": "approval"}


def _escalation_notification_body(subject: str, kind: str) -> str:
    match kind:
        case "git_push":
            return f"Approval needed to push changes to {subject}."
        case "credential_access":
            return f"Approval needed to access credential {subject}."
        case _:
            return f"Approval needed to access {subject}."


def _escalation_response_event(
    request_id: str,
    subject: str,
    kind: str,
    cmd: str,
    context: dict[str, Any],
    response: EscalationResponse,
) -> dict[str, Any]:
    common = {
        "request_id": request_id,
        "decision": response.decision,
        "decision_source": "user",
        "message": normalize_optional_message(response.message),
    }
    match kind:
        case "credential_access":
            return {"role": "credential_approval", "vault_paths": context["vault_paths"], **common}
        case "git_push":
            return {"role": "git_push_approval", "domain": subject, "command": cmd, **common}
        case _:
            return {"role": "domain_access_approval", "domain": subject, "command": cmd, **common}


class SessionApprovalMixin:
    _notification_router: NotificationRouter | None
    _session_mgr: SessionManager
    _sandbox_mgr: SandboxManager

    if TYPE_CHECKING:

        async def _broadcast(self, active: ActiveSession, method: str, *args: Any, **kwargs: Any) -> None: ...
        async def _clear_pending_notification(self, active: ActiveSession, session_id: str, notif_id: str) -> None: ...
        def _session_changed(self, session_id: str) -> None: ...
        async def request_opened(self, active: ActiveSession) -> None: ...
        async def requests_closed(self, active: ActiveSession) -> None: ...
        def llm_request_recording(self, active: ActiveSession) -> AbstractContextManager[Any, bool | None]: ...
        def _assert_llm_budget_available(self, active: ActiveSession) -> None: ...
        def _remaining_aux_usage_limits(self, active: ActiveSession) -> UsageLimits | None: ...

    def _record_tool_call_event(
        self,
        session_id: str,
        *,
        tool: str,
        args: dict[str, Any],
        detail: str,
        approval_source: ApprovalSource | None = None,
        approval_verdict: ApprovalVerdict | None = None,
        approval_explanation: str | None = None,
        approval_comment: str | None = None,
        parent_tool_id: str | None = None,
        match_args: dict[str, Any] | None = None,
        model_tool_call_id: str | None = None,
    ) -> str:
        normalized_args = normalize_tool_call_args(tool, args)
        matching_args = normalize_tool_call_args(tool, match_args) if match_args is not None else normalized_args
        event: dict[str, Any] = {
            "role": "tool_call",
            "tool": tool,
            "args": normalized_args,
            "detail": detail,
            "approval_source": approval_source,
            "approval_verdict": approval_verdict,
            "approval_explanation": approval_explanation,
        }
        if parent_tool_id is not None:
            event["parent_tool_id"] = parent_tool_id
        if approval_comment is not None:
            event["approval_comment"] = approval_comment
        if model_tool_call_id is not None:
            # What the turn's span notices name the call by: a reloaded chat finds the call's card with it.
            event["model_tool_call_id"] = model_tool_call_id

        is_pending_sentinel_update = approval_source == "sentinel" and approval_verdict is None
        should_update_existing = approval_source in {"sentinel", "user"} and (
            approval_verdict is not None or (tool == "proxy_domain" and is_pending_sentinel_update)
        )

        def _mutate(events: list[dict[str, Any]]) -> str:
            if should_update_existing:
                for index in range(len(events) - 1, -1, -1):
                    existing = events[index]
                    if existing.get("role") != "tool_call":
                        continue
                    if existing.get("tool") != tool:
                        continue
                    # A verdict that lands after its exec ended knows no parent: the pending card it
                    # finishes still has its exec's, and keeps it.
                    if parent_tool_id is not None and existing.get("parent_tool_id") != parent_tool_id:
                        continue
                    if existing.get("approval_source") != "sentinel":
                        continue
                    if existing.get("approval_verdict") not in (None, "escalate"):
                        continue
                    existing_args = existing.get("args")
                    if not isinstance(existing_args, dict):
                        continue
                    if any(existing_args.get(key) != value for key, value in matching_args.items()):
                        continue

                    tool_id = str(existing.get("tool_id") or uuid.uuid4())
                    events[index] = {**existing, **event, "tool_id": tool_id}
                    return tool_id

            tool_id = str(uuid.uuid4())
            events.append({**event, "tool_id": tool_id})
            return tool_id

        return self._session_mgr.update_events(session_id, _mutate)

    def _make_escalation_cb(
        self,
        active: ActiveSession,
    ) -> Callable[[str, str, dict[str, Any]], Awaitable[UserEscalationDecision | None]]:
        """Build a callback that broadcasts sentinel escalations to subscribers.

        It returns None when the request closed without the user's answer (superseded, exec or turn ended).
        """

        async def _escalate(session_id: str, subject: str, context: dict[str, Any]) -> UserEscalationDecision | None:
            request_id = secrets.token_hex(8)
            notif_id = build_escalation_notification_id(session_id, request_id)
            cmd = context.get("command", "")
            kind = context.get("kind", "domain_access")

            # Auto-deny stale pending escalations of the same kind+key. An exec's end closes its own, but a
            # push needs no exec (the UI's push button, a process an exec left behind): when its git
            # client is gone, the old escalation callback still waits for its answer.
            match_key = {"git_push": "ref", "credential_access": "vault_path"}.get(kind, "domain")
            match_val = context.get(match_key, subject)
            for old in list(active.pending_escalations):
                if old.get("kind") == kind and old.get(match_key) == match_val:
                    logger.info(f"Superseding stale {kind} escalation {old['request_id']} for {match_val}")
                    active.escalation_waiters.release(old["request_id"])

            try:
                # Wait from before the request is announced on, so an immediate answer is not missed.
                with (
                    span("wait", subject, reason=_WAIT_REASONS[kind]),
                    active.escalation_waiters.waiting(request_id) as answer,
                ):
                    await self._announce_escalation(
                        active, session_id, request_id, notif_id, subject, kind, cmd, context
                    )
                    self._session_changed(session_id)
                    await self.request_opened(active)
                    response = await answer
                # An answer can resolve the future just before the exec or the turn closes the request
                # (as denied) and this waiter resumes only afterwards: the closure wins.
                if not any(p["request_id"] == request_id for p in active.pending_escalations):
                    response = None

                if response is not None:
                    active.autonomy.note_user_decision()
                    self._session_mgr.append_events(
                        session_id, [_escalation_response_event(request_id, subject, kind, cmd, context, response)]
                    )
            except asyncio.CancelledError:
                # Nobody waits for the answer anymore; left open, the request would stay answerable.
                self._close_open_escalations(session_id, WAITER_CANCELLED_MESSAGE, request_id=request_id)
                raise
            finally:
                active.pending_escalations = [p for p in active.pending_escalations if p["request_id"] != request_id]
                self._session_changed(session_id)
                await self.requests_closed(active)
                await self._clear_pending_notification(active, session_id, notif_id)
            if response is None:
                return None
            return UserEscalationDecision(
                allowed=response.decision != "deny", message=normalize_optional_message(response.message)
            )

        return _escalate

    def _close_open_escalations(self, session_id: str, message: str, *, request_id: str | None = None) -> None:
        """Record a system denial for the session's unanswered escalations, or only for *request_id*."""
        closing = closing_events_for_open_escalations(
            self._session_mgr.load_events(session_id), message, request_id=request_id
        )
        if closing:
            logger.info(f"Closing {len(closing)} unanswered escalation(s) in session {session_id}: {message}")
            self._session_mgr.append_events(session_id, closing)

    def _make_exec_end_cb(self, active: ActiveSession, security: SessionSecurity) -> ExecEndCallback:
        """Build the callback that settles an exec's boundary requests when it ends.

        One exec runs per session at a time, so every escalation open at that point was raised for the
        ending one: an answer could not reach the process that asked. They close as denied, and the agent
        is told, since the command itself often saw no more than a timeout.
        """
        session_id = active.state.session_id

        async def _exec_ended(cancelled: bool) -> None:
            security.end_exec()
            if active.pending_escalations:
                for pending in active.pending_escalations:
                    security.note_for_exec_report(format_unanswered_notice(escalation_subject_for_agent(pending)))
                self._close_open_escalations(session_id, EXEC_ENDED_MESSAGE)
                # Each waiter finds its request gone and denies; it does the rest of its cleanup itself.
                active.escalation_waiters.release_all()
                active.pending_escalations.clear()
            await security.settle_exec(report=not cancelled)

        return _exec_ended

    async def _announce_escalation(
        self,
        active: ActiveSession,
        session_id: str,
        request_id: str,
        notif_id: str,
        subject: str,
        kind: str,
        cmd: str,
        context: dict[str, Any],
    ) -> None:
        """Record the escalation request, show it to subscribers, and notify the owner."""
        if kind == "git_push":
            ref = context.get("ref", subject)
            explanation = context.get("explanation", "")
            changed_files: list[str] = context["changed_files"]
            left_out: list[dict[str, Any]] = context["changed_files_left_out"]
            self._session_mgr.append_events(
                session_id,
                [
                    {
                        "role": "git_push_approval",
                        "request_id": request_id,
                        "ref": ref,
                        "explanation": explanation,
                        "changed_files": changed_files,
                        "changed_files_left_out": left_out,
                    }
                ],
            )
            active.pending_escalations.append(
                {
                    "request_id": request_id,
                    "kind": "git_push",
                    "ref": ref,
                    "explanation": explanation,
                    "changed_files": changed_files,
                    "changed_files_left_out": left_out,
                }
            )
            await self._broadcast(
                active,
                "on_git_push_approval_request",
                request_id,
                ref,
                explanation,
                changed_files,
                [LeftOutPaths.model_validate(missing) for missing in left_out],
            )
        elif kind == "credential_access":
            # Credentials and, for an up-front request, the domains it declared next to them.
            vault_paths: list[str] = context["vault_paths"]
            names: list[str] = context["names"]
            descriptions: list[str] = context["descriptions"]
            domains: list[str] = context["domains"]
            explanation = context["explanation"]
            self._session_mgr.append_events(
                session_id,
                [
                    {
                        "role": "credential_approval",
                        "request_id": request_id,
                        "vault_paths": vault_paths,
                        "names": names,
                        "descriptions": descriptions,
                        "domains": domains,
                        "explanation": explanation,
                    }
                ],
            )
            active.pending_escalations.append(
                {
                    "request_id": request_id,
                    "kind": "credential_access",
                    "vault_path": context["vault_path"],
                    "vault_paths": vault_paths,
                    "names": names,
                    "descriptions": descriptions,
                    "domains": domains,
                    "explanation": explanation,
                }
            )
            await self._broadcast(
                active,
                "on_credential_approval_request",
                request_id,
                vault_paths,
                names,
                descriptions,
                domains,
                explanation,
            )
        else:
            self._session_mgr.append_events(
                session_id,
                [{"role": "domain_access_approval", "request_id": request_id, "domain": subject, "command": cmd}],
            )
            active.pending_escalations.append(
                {"request_id": request_id, "kind": "domain_access", "domain": subject, "command": cmd}
            )
            await self._broadcast(active, "on_domain_access_approval_request", request_id, subject, cmd)

        if self._notification_router is not None:
            delivered = await self._notification_router.dispatch_escalation(
                session_id=session_id,
                request_id=request_id,
                title="Action Required",
                body=_escalation_notification_body(subject, kind),
            )
            if delivered.delivered_subscription_ids:
                active.pending_notifications[notif_id] = delivered.delivered_subscription_ids

    def _running_tool_id(self, active: ActiveSession) -> str | None:
        """Tool id of the agent call that runs the session's exec: the sandbox asks on that exec's behalf."""
        running = self._sandbox_mgr.running_exec(active.state.session_id)
        if running is None or running.tool_call_id is None:
            return None
        call = active.running_tool_calls.get(running.tool_call_id)
        return call.tool_id if call is not None else None

    def _make_domain_info_cb(
        self,
        active: ActiveSession,
    ) -> Callable[
        [
            str,
            str,
            ApprovalSource | None,
            ApprovalVerdict | None,
            str | None,
        ],
        None,
    ]:
        """Build a callback that broadcasts domain access decisions to subscribers."""
        session_id = active.state.session_id

        def _notify(
            domain: str,
            detail: str,
            approval_source: ApprovalSource | None = None,
            approval_verdict: ApprovalVerdict | None = None,
            approval_explanation: str | None = None,
        ) -> None:
            parent_id = self._running_tool_id(active)
            tool_id = self._record_tool_call_event(
                session_id,
                tool="proxy_domain",
                args={"domain": domain},
                detail=detail,
                approval_source=approval_source,
                approval_verdict=approval_verdict,
                approval_explanation=approval_explanation,
                parent_tool_id=parent_id,
            )
            task = asyncio.ensure_future(
                self._broadcast(
                    active,
                    "on_domain_info",
                    domain,
                    detail,
                    approval_source,
                    approval_verdict,
                    approval_explanation,
                    tool_id,
                    parent_id,
                )
            )
            active._pending_sends.add(task)
            task.add_done_callback(active._pending_sends.discard)

        return _notify

    def _make_push_info_cb(
        self,
        active: ActiveSession,
    ) -> Callable[
        [
            str,
            str,
            str,
            ApprovalSource | None,
            ApprovalVerdict | None,
            str | None,
            str | None,
        ],
        Awaitable[None],
    ]:
        """Build a callback that broadcasts git push decisions to subscribers."""
        session_id = active.state.session_id

        async def _notify(
            ref: str,
            decision: str,
            detail: str,
            approval_source: ApprovalSource | None = None,
            approval_verdict: ApprovalVerdict | None = None,
            approval_explanation: str | None = None,
            approval_comment: str | None = None,
        ) -> None:
            parent_id = self._running_tool_id(active)
            tool_id = self._record_tool_call_event(
                session_id,
                tool="git_push",
                args={"ref": ref, "decision": decision},
                detail=detail,
                approval_source=approval_source,
                approval_verdict=approval_verdict,
                approval_explanation=approval_explanation,
                approval_comment=approval_comment,
                parent_tool_id=parent_id,
                match_args={"ref": ref},
            )
            await self._broadcast(
                active,
                "on_git_push_info",
                ref,
                decision,
                detail,
                approval_source,
                approval_verdict,
                approval_explanation,
                tool_id,
                parent_id,
                approval_comment=approval_comment,
            )

        return _notify

    def _make_credential_info_cb(
        self,
        active: ActiveSession,
    ) -> Callable[
        [
            str,
            str,
            str,
            ApprovalSource | None,
            ApprovalVerdict | None,
            str | None,
        ],
        None,
    ]:
        """Build a callback that broadcasts credential access decisions to subscribers."""
        session_id = active.state.session_id

        def _notify(
            vault_path: str,
            name: str,
            detail: str,
            approval_source: ApprovalSource | None = None,
            approval_verdict: ApprovalVerdict | None = None,
            approval_explanation: str | None = None,
        ) -> None:
            parent_id = self._running_tool_id(active)
            tool_id = self._record_tool_call_event(
                session_id,
                tool="credential_access",
                args={"vault_path": vault_path, "name": name},
                detail=detail,
                approval_source=approval_source,
                approval_verdict=approval_verdict,
                approval_explanation=approval_explanation,
                parent_tool_id=parent_id,
                match_args={"vault_path": vault_path},
            )
            task = asyncio.ensure_future(
                self._broadcast(
                    active,
                    "on_credential_info",
                    vault_path,
                    name,
                    detail,
                    approval_source,
                    approval_verdict,
                    approval_explanation,
                    tool_id,
                    parent_id,
                )
            )
            active._pending_sends.add(task)
            task.add_done_callback(active._pending_sends.discard)

        return _notify

    def _make_domain_eval_cb(
        self,
        security: SessionSecurity,
        sentinel: Sentinel,
        active: ActiveSession,
    ) -> Callable[[str, RunningExec], Awaitable[BoundaryEvaluation]]:
        """Build a callback for SandboxManager.request_domain_approval."""

        async def _eval(domain: str, running: RunningExec) -> BoundaryEvaluation:
            with self.llm_request_recording(active):
                try:
                    return await security_mod.evaluate_domain_with(
                        security,
                        sentinel,
                        domain,
                        running.command,
                        exec_id=running.exec_id,
                        follow_up=running.boundary_reviewed,
                        usage_tracker=active.usage_tracker,
                        assert_llm_budget_available=lambda: self._assert_llm_budget_available(active),
                        usage_limits=self._remaining_aux_usage_limits(active),
                    )
                except SessionBudgetExceededError as exc:
                    logger.info(f"Session budget blocked domain evaluation for {active.state.session_id}: {exc}")
                    return BoundaryEvaluation(allowed=False, rejection=str(exc))
                except UsageLimitExceeded as exc:
                    logger.info(f"Usage limits blocked domain evaluation for {active.state.session_id}: {exc}")
                    return BoundaryEvaluation(allowed=False, rejection=str(exc))

        return _eval

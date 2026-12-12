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
from ..sandbox.exec_scope import RunningExec, current_asking_exec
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
from .types import ActiveSession, ReviewRow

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
        model_tool_call_id: str | None = None,
        update_tool_id: str | None = None,
    ) -> str:
        """Append a tool call event and return its tool id; with *update_tool_id*, bring that row up to date
        instead (it keeps what the new state does not name, such as its parent)."""
        event: dict[str, Any] = {
            "role": "tool_call",
            "tool": tool,
            "args": normalize_tool_call_args(tool, args),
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

        def _mutate(events: list[dict[str, Any]]) -> str:
            if update_tool_id is not None:
                for index in range(len(events) - 1, -1, -1):
                    if events[index].get("tool_id") == update_tool_id:
                        events[index] = {**events[index], **event}
                        return update_tool_id
            # Also for a row a rewind has removed meanwhile: the decision is recorded on its own.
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

    def _record_boundary_row(
        self,
        active: ActiveSession,
        *,
        tool: str,
        subject: str,
        args: dict[str, Any],
        detail: str,
        approval_source: ApprovalSource | None,
        approval_verdict: ApprovalVerdict | None,
        approval_explanation: str | None,
        approval_comment: str | None = None,
    ) -> tuple[str, str | None]:
        """Record a notice about a boundary request (*subject*: its domain, vault path or ref) of the exec
        that asked; returns the row's tool id and its parent's.

        A review's notices go to one row: "reviewing" opens it, the sentinel's or the user's decision
        finishes it. The row is found by the exec that asked, not by what runs when the notice arrives: a
        verdict can come back after its exec ended and the next one asked for the same thing.
        """
        asking = current_asking_exec()
        review = (asking.exec_id if asking is not None else None, tool, subject)
        opens_review = approval_source == "sentinel" and approval_verdict is None
        decides_review = approval_source in {"sentinel", "user"} and approval_verdict is not None
        open_row = active.rows_under_review.get(review) if opens_review or decides_review else None
        if decides_review:
            active.rows_under_review.pop(review, None)
        if open_row is not None:
            parent_id = open_row.parent_tool_id
        else:
            # The agent call that runs the exec: the UI nests the row under its card. Looked up only for
            # a new row: models reuse call ids, so later the id may name another exec's call.
            call = active.running_tool_calls.get(asking.tool_call_id or "") if asking is not None else None
            parent_id = call.tool_id if call is not None else None
        tool_id = self._record_tool_call_event(
            active.state.session_id,
            tool=tool,
            args=args,
            detail=detail,
            approval_source=approval_source,
            approval_verdict=approval_verdict,
            approval_explanation=approval_explanation,
            approval_comment=approval_comment,
            # An update names no parent: the row keeps the one it was opened with.
            parent_tool_id=parent_id if open_row is None else None,
            update_tool_id=open_row.tool_id if open_row is not None else None,
        )
        if opens_review:
            active.rows_under_review[review] = ReviewRow(tool_id=tool_id, parent_tool_id=parent_id)
        return tool_id, parent_id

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

        def _notify(
            domain: str,
            detail: str,
            approval_source: ApprovalSource | None = None,
            approval_verdict: ApprovalVerdict | None = None,
            approval_explanation: str | None = None,
        ) -> None:
            tool_id, parent_id = self._record_boundary_row(
                active,
                tool="proxy_domain",
                subject=domain,
                args={"domain": domain},
                detail=detail,
                approval_source=approval_source,
                approval_verdict=approval_verdict,
                approval_explanation=approval_explanation,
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

        async def _notify(
            ref: str,
            decision: str,
            detail: str,
            approval_source: ApprovalSource | None = None,
            approval_verdict: ApprovalVerdict | None = None,
            approval_explanation: str | None = None,
            approval_comment: str | None = None,
        ) -> None:
            tool_id, parent_id = self._record_boundary_row(
                active,
                tool="git_push",
                subject=ref,
                args={"ref": ref, "decision": decision},
                detail=detail,
                approval_source=approval_source,
                approval_verdict=approval_verdict,
                approval_explanation=approval_explanation,
                approval_comment=approval_comment,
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

        def _notify(
            vault_path: str,
            name: str,
            detail: str,
            approval_source: ApprovalSource | None = None,
            approval_verdict: ApprovalVerdict | None = None,
            approval_explanation: str | None = None,
        ) -> None:
            tool_id, parent_id = self._record_boundary_row(
                active,
                tool="credential_access",
                subject=vault_path,
                args={"vault_path": vault_path, "name": name},
                detail=detail,
                approval_source=approval_source,
                approval_verdict=approval_verdict,
                approval_explanation=approval_explanation,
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

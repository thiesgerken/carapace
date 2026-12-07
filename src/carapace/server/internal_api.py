"""The pre-receive hook's API: the sentinel's review of a sandbox push.

Served on 127.0.0.1 only, so sandbox containers cannot reach it; that is why its routes carry no auth.
"""

from __future__ import annotations

from fastapi import FastAPI
from pydantic import BaseModel
from pydantic_ai.exceptions import UsageLimitExceeded

from ..automation_access import limiting_automation, push_refusal
from ..git.flake_lock import summarize_lock_change
from ..security import deny_push_by_policy, evaluate_push_with
from ..usage import SessionBudgetExceededError
from .state import server_module

server = server_module()

internal_app = FastAPI(title="carapace Internal")


class FlakeLockChange(BaseModel):
    path: str
    # None where the lock does not exist on that side of the push.
    old: str | None
    new: str | None


class PushEvalRequest(BaseModel):
    session_id: str
    ref: str
    is_default_branch: bool
    commits: str
    diff: str
    # The files the push changes; none for a deleted ref.
    changed_paths: list[str]
    flake_locks: list[FlakeLockChange]


@internal_app.post("/internal/sentinel/evaluate-push")
async def evaluate_push(req: PushEvalRequest) -> dict[str, str]:
    """Evaluate a Git push via the sentinel. Called by the pre-receive hook."""
    try:
        active = server._engine.get_or_activate(req.session_id)
    except KeyError:
        return {"verdict": "deny", "reason": "Session not found"}
    if active.security is None or active.sentinel is None:
        return {"verdict": "deny", "reason": "Session not initialized"}
    automation = limiting_automation(active.state, server._automations_store.get_automation)
    if automation is not None and (refusal := push_refusal(automation, req.changed_paths)) is not None:
        evaluation = await deny_push_by_policy(active.security, req.ref, refusal)
        return {"verdict": "deny", "reason": evaluation.rejection}

    # The pre-receive hook runs in its own request, outside the git push that triggered it.
    with server._engine.llm_request_recording(active), server._engine.attach_sandbox_call(req.session_id):
        try:
            evaluation = await evaluate_push_with(
                active.security,
                active.sentinel,
                req.ref,
                req.is_default_branch,
                req.commits,
                req.diff,
                shared_artifacts=server._artifact_share_store.shared_slugs(active.owner),
                flake_input_changes=[
                    line for lock in req.flake_locks for line in summarize_lock_change(lock.path, lock.old, lock.new)
                ],
                usage_tracker=active.usage_tracker,
                assert_llm_budget_available=lambda: server._engine._assert_llm_budget_available(active),
                usage_limits=server._engine._remaining_aux_usage_limits(active),
            )
        except SessionBudgetExceededError as exc:
            return {"verdict": "deny", "reason": str(exc)}
        except UsageLimitExceeded as exc:
            return {"verdict": "deny", "reason": str(exc)}
    if evaluation.allowed:
        return {"verdict": "allow"}
    return {"verdict": "deny", "reason": evaluation.rejection}

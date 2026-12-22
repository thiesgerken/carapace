"""The pre-receive hook's API: the sentinel's review of a sandbox push.

Served on 127.0.0.1 only, so sandbox containers cannot reach it; that is why its routes carry no auth.
"""

from __future__ import annotations

import json

from fastapi import FastAPI
from pydantic import BaseModel
from pydantic_ai.exceptions import UsageLimitExceeded

from ..automation_access import push_refusal, session_rules
from ..git.flake_lock import summarize_lock_change
from ..git.http import PushEndedError
from ..models.git import PushedChange
from ..security import deny_push_by_policy, evaluate_push_with
from ..usage import SessionBudgetExceededError
from .state import server_module
from .validation_errors import hide_submitted_values

server = server_module()

internal_app = FastAPI(title="carapace Internal")
hide_submitted_values(internal_app)


class PushEvalRequest(BaseModel):
    push_id: str
    session_id: str
    ref: str
    is_default_branch: bool
    is_last_ref: bool
    change: PushedChange


# Several times what updating every input of a large lock takes.
_MAX_FLAKE_CHANGE_CHARS = 20_000


def _flake_input_changes(change: PushedChange) -> list[str]:
    lines: list[str] = []
    chars = left_out = 0
    for lock in change.flake_locks:
        for line in summarize_lock_change(lock.path, lock.old, lock.new):
            chars += len(line)
            if chars <= _MAX_FLAKE_CHANGE_CHARS:
                lines.append(line)
            else:
                left_out += 1
    if left_out:
        lines.append(f"{left_out} more input changes are left out here; review the raw diff")
    lines += [
        f"{json.dumps(path)}: too large or one of too many locks to render, so its input changes are unknown"
        for path in change.skipped_flake_locks
    ]
    if change.more_skipped_flake_locks:
        lines.append(
            f"{change.more_skipped_flake_locks} more flake.lock files change, and their input changes are unknown"
        )
    return lines


@internal_app.post("/internal/sentinel/evaluate-push")
async def evaluate_push(req: PushEvalRequest) -> dict[str, str]:
    """Evaluate a Git push via the sentinel. Called by the pre-receive hook."""
    try:
        active = server._engine.get_or_activate(req.session_id)
    except KeyError:
        return {"verdict": "deny", "reason": "Session not found"}
    if active.security is None or active.sentinel is None:
        return {"verdict": "deny", "reason": "Session not initialized"}
    rules = session_rules(active.state, server._automations_store.get_automation)
    if rules is not None and (refusal := push_refusal(rules)) is not None:
        with server._engine.attach_sandbox_call(req.session_id):
            evaluation = await deny_push_by_policy(active.security, req.ref, refusal)
        return {"verdict": "deny", "reason": evaluation.rejection}

    # The pre-receive hook runs in its own request, outside the git push that triggered it.
    with server._engine.llm_request_recording(active), server._engine.attach_sandbox_call(req.session_id):
        try:
            async with server._git_handler.review(req.push_id, last_ref=req.is_last_ref) as push:
                evaluation = await evaluate_push_with(
                    active.security,
                    active.sentinel,
                    req.ref,
                    req.is_default_branch,
                    req.change,
                    shared_artifacts=server._artifact_share_store.shared_slugs(active.owner),
                    flake_input_changes=_flake_input_changes(req.change),
                    usage_tracker=active.usage_tracker,
                    assert_llm_budget_available=lambda: server._engine._assert_llm_budget_available(active),
                    usage_limits=server._engine._remaining_aux_usage_limits(active),
                )
                push.approved = evaluation.allowed
        except (SessionBudgetExceededError, UsageLimitExceeded, PushEndedError) as exc:
            return {"verdict": "deny", "reason": str(exc)}
    if evaluation.allowed:
        return {"verdict": "allow"}
    return {"verdict": "deny", "reason": evaluation.rejection}

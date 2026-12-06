from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from loguru import logger
from pydantic import BaseModel

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..automations import build_automation_run_message
from ..models.automations import (
    AutomationDefinition,
    AutomationDefinitionInput,
    AutomationsFile,
    AutomationTriggerKind,
)
from ..models.session import SessionAutomationRunContext, TurnTrigger
from ..user_defaults import apply_automation_model_defaults, effective_user_budget
from .auth import require
from .sessions import SessionInfo, archive_session, session_info
from .state import server_module

server = server_module()

router = APIRouter()

_AUTOMATION_SCHEDULER_SWEEP_SECONDS = 60


class AutomationRunRequest(BaseModel):
    data: str | None = None


class AutomationRunResult(BaseModel):
    automation_id: str
    session_id: str
    created_new_session: bool
    session: SessionInfo


async def _automations_scheduler_loop() -> None:
    """Periodically enqueue due cron-triggered automations."""
    while True:
        await asyncio.sleep(_AUTOMATION_SCHEDULER_SWEEP_SECONDS)
        try:
            await _run_due_automations_once()
        except Exception as exc:
            logger.warning(f"Automations scheduler loop error: {exc}")


async def _run_due_automations_once(*, now: datetime | None = None) -> int:
    due_runs = server._automations_scheduler.collect_due_runs(now=now)
    for due_run in due_runs:
        try:
            await _run_automation_definition(
                due_run.automation,
                trigger_kind="cron",
                triggered_at=due_run.scheduled_at,
                cron_expression=due_run.trigger.expression,
                trigger_timezone=due_run.trigger.timezone,
            )
        except ValueError as exc:
            logger.warning(f"Scheduled automation {due_run.automation.id} skipped: {exc}")
        except Exception as exc:
            logger.warning(f"Scheduled automation {due_run.automation.id} failed: {exc}")
    return len(due_runs)


async def _run_automation_definition(
    automation: AutomationDefinition,
    *,
    trigger_kind: AutomationTriggerKind,
    triggered_at: datetime | None = None,
    payload: str | None = None,
    cron_expression: str | None = None,
    trigger_timezone: str | None = None,
) -> AutomationRunResult:
    created_new_session = False
    effective_triggered_at = triggered_at or datetime.now(tz=UTC)

    def raise_automation_conflict(detail: str) -> None:
        if trigger_kind == "api":
            raise HTTPException(status_code=409, detail=detail)
        raise ValueError(detail)

    if automation.persistent_session_id is None:
        automation_user = server._auth_store.get_user(automation.user)
        if automation_user is None:
            raise_automation_conflict("Automation owner was not found")
        # Snapshot prior-run sessions before creating the new one, so a concurrent run's
        # freshly-created session can't end up in the archive set.
        previous_session_ids = (
            server._engine.session_mgr.automation_sessions(automation.id)
            if automation.archive_previous_sessions
            else []
        )
        state = server._engine.session_mgr.create_session(
            "automation",
            automation.id,
            budget=effective_user_budget(server._engine.config, automation_user.config),
            user=automation.user,
            private=automation.private,
            unattended=automation.unattended,
            ask_mode=automation.ask_mode,
            yolo_mode=automation.yolo_mode,
        )
        apply_automation_model_defaults(
            state,
            automation_user.config,
            agent_model_name=automation.agent_model_name,
            sentinel_model_name=automation.sentinel_model_name,
            title_model_name=automation.title_model_name,
        )
        created_new_session = True

        for previous_id in previous_session_ids:
            try:
                await archive_session(previous_id)
            except Exception as exc:
                logger.warning(f"Automation {automation.id} failed to archive previous session {previous_id}: {exc}")
    else:
        state = server._engine.session_mgr.load_state(automation.persistent_session_id)
        if state is None or not server._engine.session_mgr.is_owned_by(state.session_id, automation.user):
            raise_automation_conflict("Configured persistent session was not found")
        if state.attributes.unattended:
            raise_automation_conflict("Configured persistent session must be attended")
        if state.attributes.archived:
            raise_automation_conflict("Configured persistent session must not be archived")

    if server._engine.is_busy(state.session_id):
        raise_automation_conflict("Target session is busy")

    automation_run_context = SessionAutomationRunContext(
        automation_id=automation.id,
        trigger_kind=trigger_kind,
        triggered_at=effective_triggered_at,
        data=payload,
        cron_expression=cron_expression,
    )
    state.latest_automation_run = automation_run_context
    server._engine.session_mgr.save_state(state)
    server._engine.update_active_state(state.session_id, latest_automation_run=automation_run_context)

    resolved_trigger_timezone = trigger_timezone or (
        next(
            (t.timezone for t in automation.triggers if t.expression == cron_expression and t.timezone),
            None,
        )
        if cron_expression
        else None
    )
    message = build_automation_run_message(
        automation,
        trigger_kind=trigger_kind,
        triggered_at=effective_triggered_at,
        payload=payload,
        cron_expression=cron_expression,
        timezone=resolved_trigger_timezone,
    )
    trigger = TurnTrigger(
        automation_id=automation.id,
        automation_name=automation.name,
        kind=trigger_kind,
        triggered_at=effective_triggered_at,
    )
    await server._engine.submit_message(state.session_id, message, trigger=trigger)

    refreshed = server._engine.session_mgr.load_state(state.session_id)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="Session not found")
    session = session_info(refreshed)
    return AutomationRunResult(
        automation_id=automation.id,
        session_id=refreshed.session_id,
        created_new_session=created_new_session,
        session=session,
    )


@router.get("/automations", response_model=AutomationsFile)
async def list_automations(
    user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.read))],
) -> AutomationsFile:
    return AutomationsFile(automations=server._automations_store.list_automations_for_user(user.username))


@router.post("/automations", response_model=AutomationDefinition, status_code=201)
async def create_automation(
    body: AutomationDefinitionInput,
    user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.write))],
) -> AutomationDefinition:
    automation = AutomationDefinition.model_validate({**body.model_dump(mode="json"), "user": user.username})
    try:
        return server._automations_store.create_automation(automation)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/automations/{automation_id}", response_model=AutomationDefinition)
async def get_automation(
    automation_id: str, user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.read))]
) -> AutomationDefinition:
    automation = server._automations_store.get_automation_for_user(automation_id, user.username)
    if automation is None:
        raise HTTPException(status_code=404, detail="Automation not found")
    return automation


@router.put("/automations/{automation_id}", response_model=AutomationDefinition)
async def update_automation(
    automation_id: str,
    body: AutomationDefinitionInput,
    user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.write))],
) -> AutomationDefinition:
    if body.id != automation_id:
        raise HTTPException(status_code=400, detail="Automation id in path and body must match")
    existing = server._automations_store.get_automation_for_user(automation_id, user.username)
    if existing is None:
        raise HTTPException(status_code=404, detail="Automation not found")
    automation = AutomationDefinition.model_validate({**body.model_dump(mode="json"), "user": user.username})
    try:
        return server._automations_store.update_automation(automation_id, automation)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Automation not found") from exc


@router.delete("/automations/{automation_id}", status_code=204)
async def delete_automation(
    automation_id: str, user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.write))]
) -> Response:
    if server._automations_store.get_automation_for_user(automation_id, user.username) is None:
        raise HTTPException(status_code=404, detail="Automation not found")
    deleted = server._automations_store.delete_automation(automation_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Automation not found")
    return Response(status_code=204)


@router.post("/automations/{automation_id}/run", response_model=AutomationRunResult)
async def run_automation(
    automation_id: str,
    user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.write))],
    body: AutomationRunRequest | None = None,
) -> AutomationRunResult:
    automation = server._automations_store.get_automation_for_user(automation_id, user.username)
    if automation is None:
        raise HTTPException(status_code=404, detail="Automation not found")

    body = body or AutomationRunRequest()
    return await _run_automation_definition(
        automation,
        trigger_kind="api",
        payload=body.data,
    )

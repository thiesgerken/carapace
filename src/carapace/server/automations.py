from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from loguru import logger
from pydantic import BaseModel

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..automation_access import AutomationAccess, resolve_access
from ..automation_runs import RunCost, run_cost, turn_costs
from ..automations import build_automation_run_message, next_run_at
from ..models.automations import (
    AutomationDefinition,
    AutomationDefinitionInput,
    AutomationRun,
    AutomationTriggerKind,
)
from ..models.session import SessionAutomationRunContext, SessionOwner, TurnTrigger
from ..session.errors import SessionConflictError
from ..user_defaults import apply_automation_model_defaults, apply_user_model_defaults, effective_user_budget
from ..ws_models import TurnMessage
from .auth import require
from .sessions import SessionInfo, archive_session, keyset_cursor, owner_info, parse_keyset_cursor, session_info
from .state import server_module

server = server_module()

router = APIRouter()

_AUTOMATION_SCHEDULER_SWEEP_SECONDS = 60


class AutomationRunRequest(BaseModel):
    data: str | None = None
    # "manual" for the web UI's "run now", so the history tells the user's own runs from external callers.
    trigger_kind: Literal["api", "manual"] = "api"


class AutomationRunResult(BaseModel):
    automation_id: str
    session_id: str
    created_new_session: bool
    # "queued" when the session was busy, or idle with a queue a failed turn stalled.
    outcome: Literal["started", "queued"]
    session: SessionInfo


class AutomationRunInfo(AutomationRun):
    cost: RunCost | None
    # Null until the session has a title. A run goes with its session, so there is no run of a deleted one.
    session_title: str | None


class AutomationRunTotals(BaseModel):
    runs: int
    failed: int
    cost_usd: Decimal
    equivalent_cost_usd: Decimal


class AutomationSummary(BaseModel):
    next_run_at: datetime | None
    # Newest first: the card's strip, and the last run first.
    recent_runs: list[AutomationRunInfo]
    last_30_days: AutomationRunTotals


class AutomationListItem(AutomationDefinition):
    summary: AutomationSummary
    access: AutomationAccess


class AutomationList(BaseModel):
    automations: list[AutomationListItem]


class AutomationRunPage(BaseModel):
    items: list[AutomationRunInfo]
    next_cursor: str | None = None
    has_more: bool


class AutomationRunNotice(BaseModel):
    """A run was triggered or changed: the run as it is now, and its automation's summary with it."""

    type: Literal["automation_run"] = "automation_run"
    run: AutomationRunInfo
    summary: AutomationSummary


_RECENT_RUNS = 20
_TOTALS_WINDOW = timedelta(days=30)


def _run_infos(runs: list[AutomationRun]) -> list[AutomationRunInfo]:
    """*runs* with their sessions' titles and their costs, read from the sessions' request logs in one query."""
    # ponytail: reads each session's whole request log, about 140 ms for an hourly persistent session after 90 days
    # (21k records), for the list and, synchronously on the loop, for every run notice (several per run). If that
    # grows too slow, write the turn's cost onto its runs at the turn's end and add the title request, which lands
    # later.
    logs = server._engine.session_mgr.load_llm_request_logs({run.session_id for run in runs if run.turn_id})
    costs = {session_id: turn_costs(log) for session_id, log in logs.items()}
    titles = server._engine.session_mgr.session_titles({run.session_id for run in runs})
    return [
        AutomationRunInfo(
            **dict(run), cost=run_cost(run, costs.get(run.session_id, {})), session_title=titles.get(run.session_id)
        )
        for run in runs
    ]


def automation_summary(automation: AutomationDefinition, *, now: datetime | None = None) -> AutomationSummary:
    now = now or datetime.now(tz=UTC)
    runs = server._engine.session_mgr.runs
    recent = runs.recent(automation.id, limit=_RECENT_RUNS)
    window = runs.since(automation.id, now - _TOTALS_WINDOW)
    priced = {run.id: run for run in _run_infos([*recent, *window])}
    totals = [priced[run.id] for run in window]
    return AutomationSummary(
        next_run_at=next_run_at(automation, now=now),
        recent_runs=[priced[run.id] for run in recent],
        last_30_days=AutomationRunTotals(
            runs=len(totals),
            failed=sum(run.outcome == "failed" for run in totals),
            cost_usd=sum((run.cost.cost_usd for run in totals if run.cost), Decimal(0)),
            equivalent_cost_usd=sum((run.cost.equivalent_cost_usd for run in totals if run.cost), Decimal(0)),
        ),
    )


async def _list_item(automation: AutomationDefinition, *, now: datetime | None = None) -> AutomationListItem:
    repo_dir = server._knowledge_repo_registry.get_for_user(automation.user).knowledge_dir.resolve()
    return AutomationListItem(
        **dict(automation),
        summary=automation_summary(automation, now=now),
        access=await resolve_access(automation.skills, repo_dir),
    )


def run_notice(run: AutomationRun, automation: AutomationDefinition) -> AutomationRunNotice:
    summary = automation_summary(automation)
    # The changed run is almost always among the recent ones, priced already: its session's log is read once.
    info = next((r for r in summary.recent_runs if r.id == run.id), None)
    return AutomationRunNotice(run=info or _run_infos([run])[0], summary=summary)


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
        # Earlier runs of this sweep await their turns, so the automation may have changed or gone since.
        automation = server._automations_store.get_automation(due_run.automation.id)
        if automation is None:
            continue
        try:
            await _run_automation_definition(
                automation,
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
        if trigger_kind != "cron":
            raise HTTPException(status_code=409, detail=detail)
        raise ValueError(detail)

    previous_session_ids: list[str] = []
    if automation.persistent_session_id is None:
        automation_user = server._auth_store.get_user(automation.user)
        if automation_user is None:
            raise_automation_conflict("Automation owner was not found")
        # Snapshot prior-run sessions before creating the new one, so a concurrent run's
        # freshly-created session can't end up in the archive set.
        if automation.archive_previous_sessions:
            previous_session_ids = server._engine.session_mgr.owned_sessions(_owner(automation.id))
        state = server._engine.session_mgr.create_session(
            "automation",
            _owner(automation.id),
            budget=effective_user_budget(server._engine.config, automation_user.config),
            user=automation.user,
            visibility="background" if automation.start_in_background else "foreground",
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
        server._engine.session_mgr.save_state(state)
        created_new_session = True
    else:
        state = server._engine.session_mgr.load_state(automation.persistent_session_id)
        if state is None or not server._engine.session_mgr.is_owned_by(state.session_id, automation.user):
            raise_automation_conflict("Configured persistent session was not found")
        if state.attributes.unattended:
            raise_automation_conflict("Configured persistent session must be attended")
        if state.attributes.archived:
            raise_automation_conflict("Configured persistent session must not be archived")

    # Recorded before the archiving awaits: an automation deleted meanwhile takes the run with it.
    record = server._engine.session_mgr.runs.create(
        automation_id=automation.id,
        session_id=state.session_id,
        trigger_kind=trigger_kind,
        triggered_at=effective_triggered_at,
    )

    for previous_id in previous_session_ids:
        try:
            await archive_session(previous_id)
        except Exception as exc:
            logger.warning(f"Automation {automation.id} failed to archive previous session {previous_id}: {exc}")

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
    run = TurnMessage(
        content=message,
        run_id=record.id,
        trigger=TurnTrigger(
            automation_id=automation.id,
            automation_name=automation.name,
            automation_icon=automation.icon,
            kind=trigger_kind,
            triggered_at=effective_triggered_at,
        ),
        run_context=SessionAutomationRunContext(
            automation_id=automation.id,
            trigger_kind=trigger_kind,
            triggered_at=effective_triggered_at,
            data=payload,
            cron_expression=cron_expression,
        ),
    )
    # A busy session, or one whose queue a failed turn stalled, queues the run instead of refusing it.
    try:
        answer = await server._engine.submit_run(state.session_id, run)
    except SessionConflictError:
        server._engine.session_mgr.runs.fail(record.id)
        raise

    refreshed = server._engine.session_mgr.load_state(state.session_id)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="Session not found")
    session = session_info(refreshed)
    return AutomationRunResult(
        automation_id=automation.id,
        session_id=refreshed.session_id,
        created_new_session=created_new_session,
        outcome=answer.outcome,
        session=session,
    )


def _owner(automation_id: str) -> SessionOwner:
    return SessionOwner(kind="automation", id=automation_id)


def _check_persistent_session(automation: AutomationDefinition) -> None:
    """The persistent session must be one of the user's that belongs to no other automation."""
    session_id = automation.persistent_session_id
    if session_id is None:
        return
    session_mgr = server._engine.session_mgr
    state = session_mgr.load_state(session_id)
    if state is None or not session_mgr.is_owned_by(session_id, automation.user):
        raise HTTPException(status_code=409, detail="Configured persistent session was not found")
    if state.owner is not None and state.owner != _owner(automation.id):
        raise HTTPException(
            status_code=409,
            detail=f"The session already belongs to the automation {owner_info(state.owner).name!r}",
        )


@contextmanager
def _prepare_persistent_session(automation: AutomationDefinition, user: UserIdentity) -> Generator[None]:
    if automation.persistent_session_id != "@new":
        _check_persistent_session(automation)
        yield
        return

    # Session creation commits separately. A rejected save (e.g. a duplicate id) must not leave a chat behind.
    session_mgr = server._engine.session_mgr
    with ExitStack() as rollback:
        state = session_mgr.create_session(
            "automation",
            user=automation.user,
            budget=effective_user_budget(server._engine.config, user.config),
            visibility="background",
        )
        rollback.callback(session_mgr.delete_session, state.session_id)
        state.title = automation.name
        apply_user_model_defaults(state, user.config)
        session_mgr.save_state(state)
        automation.persistent_session_id = state.session_id
        yield
        rollback.pop_all()


def _move_persistent_session(automation: AutomationDefinition, *, previous_session_id: str | None) -> None:
    """Release the persistent session the automation leaves and take the new one. A left session the user deleted
    is skipped, and so is one the automation created: those keep their owner while it exists."""
    left = previous_session_id if previous_session_id != automation.persistent_session_id else None
    left_state = server._engine.session_mgr.load_state(left) if left is not None else None
    if left_state is not None and left_state.origin == "user":
        server._engine.set_owner(left_state.session_id, None)
    if automation.persistent_session_id is not None:
        server._engine.set_owner(automation.persistent_session_id, _owner(automation.id))


@router.get("/automations", response_model=AutomationList)
async def list_automations(
    user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.read))],
) -> AutomationList:
    now = datetime.now(tz=UTC)
    return AutomationList(
        automations=[
            await _list_item(automation, now=now)
            for automation in server._automations_store.list_automations_for_user(user.username)
        ]
    )


@router.post("/automations", response_model=AutomationListItem, status_code=201)
async def create_automation(
    body: AutomationDefinitionInput,
    user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.write))],
) -> AutomationListItem:
    automation = AutomationDefinition.model_validate({**body.model_dump(mode="json"), "user": user.username})
    with _prepare_persistent_session(automation, user):
        try:
            created = server._automations_store.create_automation(automation)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    _move_persistent_session(created, previous_session_id=None)
    return await _list_item(created)


@router.get("/automations/{automation_id}", response_model=AutomationListItem)
async def get_automation(
    automation_id: str, user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.read))]
) -> AutomationListItem:
    automation = server._automations_store.get_automation_for_user(automation_id, user.username)
    if automation is None:
        raise HTTPException(status_code=404, detail="Automation not found")
    return await _list_item(automation)


# The access settings (docs/automations.md, "Access"): a replace without them keeps them as stored.
_KEPT_WHEN_OMITTED = {"skills", "credentials", "knowledge_push"}


@router.put("/automations/{automation_id}", response_model=AutomationListItem)
async def update_automation(
    automation_id: str,
    body: AutomationDefinitionInput,
    user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.write))],
) -> AutomationListItem:
    if body.id != automation_id:
        raise HTTPException(status_code=400, detail="Automation id in path and body must match")
    existing = server._automations_store.get_automation_for_user(automation_id, user.username)
    if existing is None:
        raise HTTPException(status_code=404, detail="Automation not found")
    # A client that predates a limit must not lift it by leaving the field out: the stored value stays.
    kept = existing.model_dump(mode="json", include=_KEPT_WHEN_OMITTED - body.model_fields_set)
    automation = AutomationDefinition.model_validate({**body.model_dump(mode="json"), **kept, "user": user.username})
    with _prepare_persistent_session(automation, user):
        try:
            updated = server._automations_store.update_automation(automation_id, automation)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Automation not found") from exc
    _move_persistent_session(updated, previous_session_id=existing.persistent_session_id)
    # Listed sessions carry their owner's name: a rename has to reach them although no session changed.
    await server._session_list_cache.invalidate()
    return await _list_item(updated)


@router.delete("/automations/{automation_id}", status_code=204)
async def delete_automation(
    automation_id: str, user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.write))]
) -> Response:
    if server._automations_store.get_automation_for_user(automation_id, user.username) is None:
        raise HTTPException(status_code=404, detail="Automation not found")
    # Released first: an owner must always name an automation that exists.
    for session_id in server._engine.session_mgr.owned_sessions(_owner(automation_id)):
        server._engine.set_owner(session_id, None)
    deleted = server._automations_store.delete_automation(automation_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Automation not found")
    return Response(status_code=204)


@router.get("/automations/{automation_id}/runs", response_model=AutomationRunPage)
async def list_automation_runs(
    automation_id: str,
    user: Annotated[UserIdentity, Depends(require(Scope.automations, Access.read))],
    limit: int = Query(default=20, ge=1, le=200),
    cursor: str | None = None,
) -> AutomationRunPage:
    """The automation's runs, newest first; *cursor* is the previous page's ``next_cursor``."""
    if server._automations_store.get_automation_for_user(automation_id, user.username) is None:
        raise HTTPException(status_code=404, detail="Automation not found")
    runs, has_more = server._engine.session_mgr.runs.page(automation_id, limit=limit, after=parse_keyset_cursor(cursor))
    last = runs[-1] if has_more else None
    return AutomationRunPage(
        items=_run_infos(runs),
        next_cursor=keyset_cursor((last.triggered_at, last.id)) if last is not None else None,
        has_more=has_more,
    )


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
        trigger_kind=body.trigger_kind,
        payload=body.data,
    )

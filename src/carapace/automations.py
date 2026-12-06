from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from croniter import croniter
from sqlalchemy import delete, select, update

from .database.engine import SessionFactory, affected_rows
from .database.models import AutomationRow
from .models.automations import AutomationCronTrigger, AutomationDefinition, AutomationsFile, AutomationTriggerKind


@dataclass(frozen=True, slots=True)
class ScheduledAutomationRun:
    automation: AutomationDefinition
    trigger: AutomationCronTrigger
    scheduled_at: datetime


def build_automation_run_message(
    automation: AutomationDefinition,
    *,
    trigger_kind: AutomationTriggerKind,
    triggered_at: datetime,
    payload: str | None = None,
    cron_expression: str | None = None,
    timezone: str | None = None,
) -> str:
    title = automation.name if automation.name else automation.id
    tz = ZoneInfo(timezone) if timezone else UTC
    iso_time = triggered_at.astimezone(tz).isoformat()

    match trigger_kind:
        case "cron":
            trigger_sentence = (
                f"The automation was triggered automatically at {iso_time}"
                f" due to cron rule `{cron_expression}` on the automation."
            )
        case "manual":
            trigger_sentence = f"The automation was triggered manually at {iso_time}."
        case "api":
            trigger_sentence = f"The automation was triggered via the API at {iso_time}."
        case _:
            trigger_sentence = f"The automation was triggered at {iso_time}."

    sections = [
        f"This is an invocation of automation `{automation.id}` ({title}).",
        "",
        f"Automation instructions: {automation.prompt.rstrip()}",
        "",
        trigger_sentence,
    ]

    if payload:
        sections.append(f"\nThe following additional data was supplied for this invocation:\n\n{payload}")

    return "\n".join(sections).strip()


def next_run_at(automation: AutomationDefinition, *, now: datetime) -> datetime | None:
    """When a cron trigger fires next; None for a paused automation or one without cron triggers."""
    if not automation.enabled:
        return None
    upcoming = [
        croniter(trigger.expression, now.astimezone(ZoneInfo(trigger.timezone or "UTC"))).get_next(datetime)
        for trigger in automation.triggers
    ]
    return min(upcoming).astimezone(UTC) if upcoming else None


def _automation_columns(automation: AutomationDefinition) -> dict[str, object]:
    """Column values for an automation row: the full definition plus its queryable projections."""
    return {
        "id": automation.id,
        "user": automation.user,
        "enabled": automation.enabled,
        "name": automation.name,
        "prompt": automation.prompt,
        "memory_enabled": automation.memory_enabled,
        "data": automation,
    }


def _automation_to_row(automation: AutomationDefinition) -> AutomationRow:
    return AutomationRow(**_automation_columns(automation))


def _row_to_automation(row: AutomationRow) -> AutomationDefinition:
    return row.data


class AutomationsStore:
    def __init__(self, session_factory: SessionFactory):
        self._session_factory = session_factory

    def load(self) -> AutomationsFile:
        return AutomationsFile(automations=self.list_automations())

    def save(self, automations_file: AutomationsFile) -> AutomationsFile:
        """Replace the full automation set (bulk operations)."""
        with self._session_factory.begin() as db:
            db.execute(delete(AutomationRow))
            db.add_all(_automation_to_row(automation) for automation in automations_file.automations)
        return automations_file

    def list_automations(self) -> list[AutomationDefinition]:
        with self._session_factory() as db:
            rows = db.scalars(select(AutomationRow).order_by(AutomationRow.id)).all()
        return [_row_to_automation(row) for row in rows]

    def list_automations_for_user(self, user: str) -> list[AutomationDefinition]:
        with self._session_factory() as db:
            rows = db.scalars(select(AutomationRow).where(AutomationRow.user == user).order_by(AutomationRow.id)).all()
        return [_row_to_automation(row) for row in rows]

    def get_automation(self, automation_id: str) -> AutomationDefinition | None:
        with self._session_factory() as db:
            row = db.get(AutomationRow, automation_id)
            return _row_to_automation(row) if row is not None else None

    def get_automation_for_user(self, automation_id: str, user: str) -> AutomationDefinition | None:
        automation = self.get_automation(automation_id)
        if automation is None or automation.user != user:
            return None
        return automation

    def create_automation(self, automation: AutomationDefinition) -> AutomationDefinition:
        with self._session_factory.begin() as db:
            if db.get(AutomationRow, automation.id) is not None:
                raise ValueError(f"Automation {automation.id!r} already exists")
            db.add(_automation_to_row(automation))
        return automation

    def update_automation(self, automation_id: str, automation: AutomationDefinition) -> AutomationDefinition:
        with self._session_factory.begin() as db:
            result = db.execute(
                update(AutomationRow).where(AutomationRow.id == automation_id).values(**_automation_columns(automation))
            )
            if affected_rows(result) == 0:
                raise KeyError(automation_id)
        return automation

    def delete_automation(self, automation_id: str) -> bool:
        with self._session_factory.begin() as db:
            result = db.execute(delete(AutomationRow).where(AutomationRow.id == automation_id))
            return affected_rows(result) > 0


class AutomationsScheduler:
    def __init__(self, store: AutomationsStore, *, max_trigger_backfill: int = 100):
        self._store = store
        self._max_trigger_backfill = max_trigger_backfill
        self._last_checked_at: datetime | None = None

    @property
    def last_checked_at(self) -> datetime | None:
        return self._last_checked_at

    def collect_due_runs(self, *, now: datetime | None = None) -> list[ScheduledAutomationRun]:
        now = now or datetime.now(tz=UTC)
        if self._last_checked_at is None:
            self._last_checked_at = now
            return []
        if now <= self._last_checked_at:
            return []

        due_runs: list[ScheduledAutomationRun] = []
        for automation in self._store.list_automations():
            if not automation.enabled:
                continue
            for trigger in automation.triggers:
                due_runs.extend(
                    self._collect_due_runs_for_trigger(
                        automation,
                        trigger,
                        since=self._last_checked_at,
                        now=now,
                    )
                )

        self._last_checked_at = now
        return sorted(due_runs, key=lambda run: run.scheduled_at)

    def _collect_due_runs_for_trigger(
        self,
        automation: AutomationDefinition,
        trigger: AutomationCronTrigger,
        *,
        since: datetime,
        now: datetime,
    ) -> list[ScheduledAutomationRun]:
        timezone = ZoneInfo(trigger.timezone or "UTC")
        since_local = since.astimezone(timezone)
        now_local = now.astimezone(timezone)
        if now_local <= since_local:
            return []

        due_runs: list[ScheduledAutomationRun] = []
        if (
            now_local.microsecond == 0
            and croniter.match(trigger.expression, now_local, precision_in_seconds=1)
            and now_local > since_local
        ):
            due_runs.append(
                ScheduledAutomationRun(
                    automation=automation,
                    trigger=trigger,
                    scheduled_at=now_local.astimezone(UTC),
                )
            )

        iterator = croniter(trigger.expression, now_local)
        for _ in range(self._max_trigger_backfill):
            scheduled_local = iterator.get_prev(datetime)
            if scheduled_local <= since_local:
                break
            due_runs.append(
                ScheduledAutomationRun(
                    automation=automation,
                    trigger=trigger,
                    scheduled_at=scheduled_local.astimezone(UTC),
                )
            )

        due_runs.reverse()
        return due_runs

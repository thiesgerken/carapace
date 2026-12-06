"""The run history of automations: one row per run, from its trigger to the end of the turn that answered it.

A run is written where it is triggered, started where a turn takes it (at once or from the session's queue), and
ended where that turn ends (see docs/automations.md, "Run history").
"""

from __future__ import annotations

import secrets
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal

from pydantic import BaseModel
from sqlalchemy import ColumnElement, Select, and_, or_, select, update

from .database.engine import SessionFactory
from .database.models import AutomationRunRow
from .models.automations import AutomationRun, AutomationRunOutcome, AutomationTriggerKind
from .usage import CostSplit, LlmRequestLog

_CENT_FRACTION = Decimal("0.000001")


class RunCost(BaseModel):
    """A run's share of its turn's cost, split like everywhere else (billed, and list price)."""

    cost_usd: Decimal
    equivalent_cost_usd: Decimal


def turn_costs(log: LlmRequestLog) -> dict[str, CostSplit]:
    """What each turn's LLM requests cost (agent, sentinel, title: every request recorded for the turn)."""
    costs: dict[str, CostSplit] = defaultdict(CostSplit)
    for record in log.records:
        if record.turn_id is not None and record.cost is not None:
            costs[record.turn_id] += CostSplit(
                actual=record.cost.cost_usd or Decimal(0), equivalent=record.cost.equivalent_cost_usd or Decimal(0)
            )
    return costs


def run_cost(run: AutomationRun, costs: dict[str, CostSplit]) -> RunCost | None:
    """The run's equal share of its turn's cost; None until a turn takes it."""
    if run.turn_id is None or not run.turn_messages:
        return None
    turn = costs.get(run.turn_id, CostSplit())
    return RunCost(
        cost_usd=(turn.actual / run.turn_messages).quantize(_CENT_FRACTION),
        equivalent_cost_usd=(turn.equivalent / run.turn_messages).quantize(_CENT_FRACTION),
    )


def _run(row: AutomationRunRow) -> AutomationRun:
    return AutomationRun.model_validate(row, from_attributes=True)


def _newest_first(stmt: Select[AutomationRunRow]) -> Select[AutomationRunRow]:
    return stmt.order_by(AutomationRunRow.triggered_at.desc(), AutomationRunRow.id.desc())


class AutomationRunStore:
    """Every change of a run goes to *on_change*, so open pages follow it."""

    def __init__(self, session_factory: SessionFactory, on_change: Callable[[AutomationRun], None] | None = None):
        self._session_factory = session_factory
        self.on_change = on_change

    def create(
        self, *, automation_id: str, session_id: str, trigger_kind: AutomationTriggerKind, triggered_at: datetime
    ) -> AutomationRun:
        """Record a run as triggered: queued until a turn takes it."""
        row = AutomationRunRow(
            id=secrets.token_hex(8),
            automation_id=automation_id,
            session_id=session_id,
            trigger_kind=trigger_kind,
            triggered_at=triggered_at,
            outcome="queued",
        )
        with self._session_factory.begin() as db:
            db.add(row)
            run = _run(row)
        self._changed([run])
        return run

    def join(self, session_id: str, turn_id: str, run_ids: Sequence[str], *, turn_messages: int) -> None:
        """The turn *turn_id* took more user messages, the runs *run_ids* among them, and now has *turn_messages*:
        those runs start, and every run of the turn takes its smaller share."""
        with self._session_factory.begin() as db:
            db.execute(
                update(AutomationRunRow)
                .where(AutomationRunRow.session_id == session_id, AutomationRunRow.turn_id == turn_id)
                .values(turn_messages=turn_messages)
            )
        if run_ids:
            self._update(
                and_(AutomationRunRow.session_id == session_id, AutomationRunRow.id.in_(run_ids)),
                outcome="running",
                turn_id=turn_id,
                turn_messages=turn_messages,
                started_at=datetime.now(tz=UTC),
            )

    def retry(self, session_id: str, turn_id: str, retried_turn_id: str, *, turn_messages: int) -> None:
        """Retry ran the turn *retried_turn_id* again as *turn_id*: its runs follow the new attempt."""
        self._update(
            and_(AutomationRunRow.session_id == session_id, AutomationRunRow.turn_id == retried_turn_id),
            outcome="running",
            turn_id=turn_id,
            turn_messages=turn_messages,
            started_at=datetime.now(tz=UTC),
            ended_at=None,
        )

    def end_turn(self, session_id: str, turn_id: str, outcome: AutomationRunOutcome) -> None:
        """The turn ended: its runs still running end with *outcome*. A run Stop already cancelled stays so."""
        self._end(
            and_(
                AutomationRunRow.session_id == session_id,
                AutomationRunRow.turn_id == turn_id,
                AutomationRunRow.outcome == "running",
            ),
            outcome,
        )

    def stop(self, session_id: str) -> None:
        """The user stopped the session's running turn: its runs are cancelled, not failed."""
        self._end(and_(AutomationRunRow.session_id == session_id, AutomationRunRow.outcome == "running"), "cancelled")

    def cancel_queued(self, run_id: str) -> None:
        """The run was recalled from the queue before a turn took it."""
        self._end(and_(AutomationRunRow.id == run_id, AutomationRunRow.outcome == "queued"), "cancelled")

    def fail(self, run_id: str) -> None:
        """The run's session refused it before a turn could take it."""
        self._end(AutomationRunRow.id == run_id, "failed")

    def fail_running(self) -> None:
        """At startup: a run still running had its turn cut off by the restart."""
        self._end(AutomationRunRow.outcome == "running", "failed")

    def _end(self, where: ColumnElement[bool], outcome: AutomationRunOutcome) -> None:
        self._update(where, outcome=outcome, ended_at=datetime.now(tz=UTC))

    def _update(self, where: ColumnElement[bool], **values: object) -> None:
        with self._session_factory.begin() as db:
            ids = list(db.scalars(select(AutomationRunRow.id).where(where)))
            if not ids:
                return
            db.execute(update(AutomationRunRow).where(AutomationRunRow.id.in_(ids)).values(**values))
            runs = [_run(row) for row in db.scalars(select(AutomationRunRow).where(AutomationRunRow.id.in_(ids)))]
        self._changed(runs)

    def _changed(self, runs: list[AutomationRun]) -> None:
        if self.on_change is not None:
            for run in runs:
                self.on_change(run)

    # --- Reading ---

    def recent(self, automation_id: str, *, limit: int) -> list[AutomationRun]:
        with self._session_factory() as db:
            stmt = _newest_first(select(AutomationRunRow).where(AutomationRunRow.automation_id == automation_id))
            return [_run(row) for row in db.scalars(stmt.limit(limit))]

    def since(self, automation_id: str, since: datetime) -> list[AutomationRun]:
        with self._session_factory() as db:
            stmt = select(AutomationRunRow).where(
                AutomationRunRow.automation_id == automation_id, AutomationRunRow.triggered_at >= since
            )
            return [_run(row) for row in db.scalars(_newest_first(stmt))]

    def page(self, automation_id: str, *, limit: int, after: str | None) -> tuple[list[AutomationRun], bool]:
        """Up to *limit* runs, newest first, older than the run *after*; and whether more follow."""
        with self._session_factory() as db:
            stmt = select(AutomationRunRow).where(AutomationRunRow.automation_id == automation_id)
            if after is not None:
                cursor = db.get(AutomationRunRow, after)
                if cursor is None or cursor.automation_id != automation_id:
                    raise KeyError(after)
                stmt = stmt.where(
                    or_(
                        AutomationRunRow.triggered_at < cursor.triggered_at,
                        and_(AutomationRunRow.triggered_at == cursor.triggered_at, AutomationRunRow.id < cursor.id),
                    )
                )
            rows = list(db.scalars(_newest_first(stmt).limit(limit + 1)))
        return [_run(row) for row in rows[:limit]], len(rows) > limit

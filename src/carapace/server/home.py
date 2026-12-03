from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..memory.models import MemoryBudgetNotice
from .auth import require
from .state import server_module

server = server_module()
router = APIRouter()

# Most home notices come from memory, which shares the knowledge scope.
_Reader = Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.read))]


class PendingApproval(BaseModel):
    session_id: str
    session_title: str | None


class HomeNotices(BaseModel):
    pending_approvals: list[PendingApproval]
    failed_memory_tasks: int
    outdated_memory_records: int
    memory_budget: MemoryBudgetNotice | None


class HomeResponse(BaseModel):
    notices: HomeNotices


@router.get("/home", response_model=HomeResponse)
async def get_home(user: _Reader) -> HomeResponse:
    memory = server._memory_service
    return HomeResponse(
        notices=HomeNotices(
            pending_approvals=[
                PendingApproval(session_id=state.session_id, session_title=state.title)
                for state in server._engine.sessions_awaiting_approval(user.username)
            ],
            failed_memory_tasks=memory.failed_task_count(user.username),
            outdated_memory_records=memory.outdated_record_count(user.username),
            memory_budget=memory.budget_notice(user.username),
        ),
    )

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai import RunContext
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

from carapace.agent.autonomy import AutonomyStreak
from carapace.agent.deps import Deps
from carapace.agent.tools import create_agent
from carapace.builder.skill_builds import SkillBuilds
from carapace.builder.skill_updates import no_fetch_credentials
from carapace.credentials import CredentialRegistry
from carapace.credentials.redaction import VendedCredentials
from carapace.git.store import GitStore
from carapace.models.config import Config
from carapace.models.session import SessionState
from carapace.sandbox.manager import SandboxManager
from carapace.security.context import SessionSecurity
from carapace.usage import UsageTracker


def _deps(tmp_path: Path) -> Deps:
    return Deps(
        skill_builds=SkillBuilds(None, no_fetch_credentials),
        config=Config(),
        data_dir=tmp_path,
        knowledge_dir=tmp_path,
        session_state=SessionState.now(origin="user", session_id="s1"),
        sandbox=MagicMock(spec=SandboxManager),
        security=SessionSecurity("s1"),
        git_store=MagicMock(spec=GitStore),
        agent_model=MagicMock(spec=Model),
        agent_model_id="anthropic:claude-sonnet-4-6",
        usage_tracker=UsageTracker(),
        autonomy=AutonomyStreak(),
        credential_registry=CredentialRegistry(),
        vended_credentials=VendedCredentials(),
        load_session_events=list,
        save_session_state=lambda: None,
        record_skill_use=lambda _skill: None,
        move_session=AsyncMock(),
    )


async def _call(deps: Deps, **args: Any) -> Any:
    tool = create_agent(deps)._function_toolset.tools["move_session"]
    return await tool.function(RunContext(deps=deps, model=MagicMock(spec=Model), usage=RunUsage()), **args)


@pytest.mark.anyio
async def test_coming_forward_takes_the_reason_along(tmp_path: Path) -> None:
    deps = _deps(tmp_path)

    assert await _call(deps, visibility="foreground", reason=" Invoice waits for approval ") == (
        "The session is in the foreground now."
    )
    deps.move_session.assert_awaited_once_with("foreground", "Invoice waits for approval")


@pytest.mark.anyio
async def test_coming_forward_without_a_reason_is_refused(tmp_path: Path) -> None:
    deps = _deps(tmp_path)

    assert (await _call(deps, visibility="foreground", reason="  ")).startswith("Error: say in `reason`")
    deps.move_session.assert_not_awaited()


@pytest.mark.anyio
async def test_going_back_drops_any_reason(tmp_path: Path) -> None:
    deps = _deps(tmp_path)

    await _call(deps, visibility="background", reason="done")

    deps.move_session.assert_awaited_once_with("background", None)

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from carapace.security import evaluate_push_with
from carapace.security.context import GitPushEntry, SessionSecurity
from carapace.security.sentinel import Sentinel

from .pushed_change import pushed_change


@pytest.mark.anyio
async def test_ask_mode_denies_git_push_without_sentinel_review(tmp_path) -> None:
    session = SessionSecurity("test-session", ask_mode=True)
    sentinel = MagicMock(spec=Sentinel)
    sentinel.evaluate_push = AsyncMock()

    evaluation = await evaluate_push_with(
        session,
        sentinel,
        "origin/main",
        True,
        pushed_change("README.md"),
        shared_artifacts=set(),
        flake_input_changes=[],
    )

    assert evaluation.allowed is False
    assert evaluation.rejection == (
        "Sentinel denied this operation. Ask mode blocks git push because it writes outside the sandbox."
    )
    sentinel.evaluate_push.assert_not_awaited()
    entry = session.action_log[-1]
    assert isinstance(entry, GitPushEntry)
    assert entry.decision == "denied"
    assert entry.explanation == "Ask mode blocks git push because it writes outside the sandbox."

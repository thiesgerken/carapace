from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, call

import pytest

from carapace.git.store import GitStore
from carapace.knowledge import KnowledgeRepoRegistry
from carapace.sandbox.manager import SandboxManager
from carapace.server.runtime import KnowledgeGitConfig, KnowledgeGitRuntime


def _repo_registry(tmp_path: Path, git_store: GitStore) -> KnowledgeRepoRegistry:
    return KnowledgeRepoRegistry(tmp_path, git_store_factory=lambda _path: git_store)


@pytest.mark.anyio
async def test_knowledge_git_runtime_applies_remote_and_updates_sandbox_identity(tmp_path: Path) -> None:
    git_store = MagicMock(spec=GitStore)
    git_store.remote_branch = "main"
    git_store.author_template = "carapace <carapace@%h>"
    git_store.remote_configured = False
    git_store.add_remote = AsyncMock()
    git_store.remove_remote = AsyncMock()
    git_store.ensure_repo = AsyncMock()
    git_store.pull_from_remote = AsyncMock(return_value="Already up to date.")
    git_store.push_to_remote = AsyncMock()
    git_store.get_remote_url = AsyncMock(return_value=None)
    git_store.restore_remote = AsyncMock()
    sandbox_mgr = MagicMock(spec=SandboxManager)
    sandbox_mgr.refresh_git_identities = MagicMock()
    runtime = KnowledgeGitRuntime(repo_registry=_repo_registry(tmp_path, git_store), sandbox_mgr=sandbox_mgr)

    config = KnowledgeGitConfig(
        owner="thies",
        remote="https://git.example.test/knowledge.git",
        branch="prod",
        author="Thies <thies@example.test>",
        token="secret-token",
    )

    await runtime.apply_user_config("thies", config)

    assert runtime.config_for_user("thies") == config
    assert git_store.remote_branch == "prod"
    assert git_store.author_template == "Thies <thies@example.test>"
    git_store.add_remote.assert_awaited_once_with("https://git.example.test/knowledge.git", "secret-token")
    git_store.pull_from_remote.assert_awaited_once()
    sandbox_mgr.refresh_git_identities.assert_called_once_with("thies")


@pytest.mark.anyio
async def test_knowledge_git_runtime_rolls_back_when_remote_pull_fails(tmp_path: Path) -> None:
    previous = KnowledgeGitConfig(
        owner="thies",
        remote="https://git.example.test/old.git",
        branch="main",
        author="Thies <thies@example.test>",
        token="old-token",
    )
    git_store = MagicMock(spec=GitStore)
    git_store.remote_branch = previous.branch
    git_store.author_template = previous.author
    git_store.add_remote = AsyncMock()
    git_store.remove_remote = AsyncMock()
    git_store.ensure_repo = AsyncMock()
    git_store.pull_from_remote = AsyncMock(side_effect=RuntimeError("pull failed"))
    git_store.get_remote_url = AsyncMock(return_value="https://x-access-token:old-token@git.example.test/old.git")
    git_store.restore_remote = AsyncMock()
    sandbox_mgr = MagicMock(spec=SandboxManager)
    sandbox_mgr.refresh_git_identities = MagicMock()
    runtime = KnowledgeGitRuntime(
        repo_registry=_repo_registry(tmp_path, git_store),
        sandbox_mgr=sandbox_mgr,
        current_configs={"thies": previous},
    )

    with pytest.raises(RuntimeError, match="pull failed"):
        await runtime.apply_user_config(
            "thies",
            KnowledgeGitConfig(
                owner="thies",
                remote="https://git.example.test/new.git",
                branch="prod",
                author="Thies <thies@example.test>",
                token="new-token",
            ),
        )

    assert runtime.config_for_user("thies") == previous
    assert git_store.remote_branch == previous.branch
    assert git_store.author_template == previous.author
    assert git_store.add_remote.await_args_list == [
        call("https://git.example.test/new.git", "new-token"),
        call(previous.remote, previous.token),
    ]
    git_store.restore_remote.assert_not_awaited()
    sandbox_mgr.refresh_git_identities.assert_called_once_with("thies")


@pytest.mark.anyio
async def test_knowledge_git_runtime_rolls_back_to_existing_remote_when_cache_is_empty(tmp_path: Path) -> None:
    git_store = MagicMock(spec=GitStore)
    git_store.remote_branch = "main"
    git_store.author_template = "Thies <thies@example.test>"
    git_store.remote_configured = True
    git_store.add_remote = AsyncMock()
    git_store.remove_remote = AsyncMock()
    git_store.ensure_repo = AsyncMock()
    git_store.pull_from_remote = AsyncMock(side_effect=RuntimeError("pull failed"))
    git_store.get_remote_url = AsyncMock(return_value="https://x-access-token:old-token@git.example.test/old.git")
    git_store.restore_remote = AsyncMock()
    sandbox_mgr = MagicMock(spec=SandboxManager)
    sandbox_mgr.refresh_git_identities = MagicMock()
    runtime = KnowledgeGitRuntime(repo_registry=_repo_registry(tmp_path, git_store), sandbox_mgr=sandbox_mgr)

    with pytest.raises(RuntimeError, match="pull failed"):
        await runtime.apply_user_config(
            "thies",
            KnowledgeGitConfig(
                owner="thies",
                remote="https://git.example.test/new.git",
                branch="prod",
                author="Thies <thies@example.test>",
                token="new-token",
            ),
        )

    git_store.restore_remote.assert_awaited_once_with("https://x-access-token:old-token@git.example.test/old.git")
    git_store.remove_remote.assert_not_awaited()


@pytest.mark.anyio
async def test_knowledge_git_runtime_push_callback_checks_current_remote_state(tmp_path: Path) -> None:
    git_store = MagicMock(spec=GitStore)
    git_store.remote_configured = False
    git_store.remote_branch = "main"
    git_store.author_template = "carapace <carapace@%h>"
    git_store.push_to_remote = AsyncMock()
    git_store.add_remote = AsyncMock()
    git_store.remove_remote = AsyncMock()
    git_store.ensure_repo = AsyncMock()
    git_store.pull_from_remote = AsyncMock(return_value="Already up to date.")
    git_store.get_remote_url = AsyncMock(return_value=None)
    git_store.restore_remote = AsyncMock()
    sandbox_mgr = MagicMock(spec=SandboxManager)
    sandbox_mgr.refresh_git_identities = MagicMock()
    runtime = KnowledgeGitRuntime(repo_registry=_repo_registry(tmp_path, git_store), sandbox_mgr=sandbox_mgr)

    await runtime.push_if_configured("thies")
    git_store.push_to_remote.assert_not_awaited()

    await runtime.apply_user_config(
        "thies",
        KnowledgeGitConfig(
            owner="thies",
            remote="https://git.example.test/thies.git",
            branch="prod",
            author="Thies <thies@example.test>",
            token="secret-token",
        ),
    )
    git_store.remote_branch = "main"
    git_store.author_template = "carapace <carapace@%h>"
    git_store.remote_configured = True
    await runtime.push_if_configured("thies")

    git_store.push_to_remote.assert_awaited_once()
    assert git_store.remote_branch == "prod"
    assert git_store.author_template == "Thies <thies@example.test>"


@pytest.mark.anyio
async def test_pull_and_push_for_user_report_not_ok_without_remote(tmp_path: Path) -> None:
    git_store = MagicMock(spec=GitStore)
    git_store.remote_configured = False
    git_store.remote_branch = "main"
    git_store.author_template = "carapace <carapace@%h>"
    git_store.pull_from_remote = AsyncMock(return_value="Pulled")
    git_store.push_to_remote = AsyncMock()
    sandbox_mgr = MagicMock(spec=SandboxManager)
    runtime = KnowledgeGitRuntime(repo_registry=_repo_registry(tmp_path, git_store), sandbox_mgr=sandbox_mgr)

    pull_ok, pull_msg = await runtime.pull_for_user("thies")
    assert pull_ok is False
    assert "No external remote" in pull_msg
    git_store.pull_from_remote.assert_not_awaited()

    push_ok, push_msg = await runtime.push_for_user("thies")
    assert push_ok is False
    assert "No external remote" in push_msg
    git_store.push_to_remote.assert_not_awaited()

    git_store.remote_configured = True
    pull_ok, pull_msg = await runtime.pull_for_user("thies")
    assert pull_ok is True
    assert pull_msg == "Pulled"
    git_store.pull_from_remote.assert_awaited_once()

    push_ok, _ = await runtime.push_for_user("thies")
    assert push_ok is True
    git_store.push_to_remote.assert_awaited_once()


@pytest.mark.anyio
async def test_knowledge_git_runtime_keeps_other_user_repo_state_unchanged(tmp_path: Path) -> None:
    def make_git_store(branch: str, author: str) -> MagicMock:
        git_store = MagicMock(spec=GitStore)
        git_store.remote_branch = branch
        git_store.author_template = author
        git_store.remote_configured = False
        git_store.add_remote = AsyncMock()
        git_store.remove_remote = AsyncMock()
        git_store.ensure_repo = AsyncMock()
        git_store.pull_from_remote = AsyncMock(return_value="Already up to date.")
        git_store.push_to_remote = AsyncMock()
        git_store.get_remote_url = AsyncMock(return_value=None)
        git_store.restore_remote = AsyncMock()
        return git_store

    stores = {
        "thies": make_git_store("main", "carapace <carapace@%h>"),
        "ada": make_git_store("stable", "Ada <ada@example.test>"),
    }
    repo_registry = KnowledgeRepoRegistry(tmp_path, git_store_factory=lambda path: stores[path.name])
    sandbox_mgr = MagicMock(spec=SandboxManager)
    sandbox_mgr.refresh_git_identities = MagicMock()
    runtime = KnowledgeGitRuntime(
        repo_registry=repo_registry,
        sandbox_mgr=sandbox_mgr,
        current_configs={
            "ada": KnowledgeGitConfig(
                owner="ada",
                remote="https://git.example.test/ada.git",
                branch="stable",
                author="Ada <ada@example.test>",
                token="ada-token",
            )
        },
    )

    repo_registry.get_for_user("thies")
    repo_registry.get_for_user("ada")

    thies_config = KnowledgeGitConfig(
        owner="thies",
        remote="https://git.example.test/thies.git",
        branch="prod",
        author="Thies <thies@example.test>",
        token="thies-token",
    )

    await runtime.apply_user_config("thies", thies_config)

    assert runtime.config_for_user("thies") == thies_config
    assert runtime.config_for_user("ada") is not None
    assert stores["thies"].remote_branch == "prod"
    assert stores["thies"].author_template == "Thies <thies@example.test>"
    stores["thies"].add_remote.assert_awaited_once_with("https://git.example.test/thies.git", "thies-token")
    stores["ada"].ensure_repo.assert_not_awaited()
    stores["ada"].add_remote.assert_not_awaited()
    assert stores["ada"].remote_branch == "stable"
    assert stores["ada"].author_template == "Ada <ada@example.test>"

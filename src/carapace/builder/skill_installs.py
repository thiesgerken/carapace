"""Installing and uninstalling a skill from the web UI: a dry run on the builder, kept as a preview, then committed.

It mirrors the update flow (skill_updates.py): the builder edits a copy of skills/ at HEAD (flake-edit, then
`nix flake lock`), and the server keeps the result in memory under an id. Committing it writes exactly that, if
skills/ at HEAD is still the tree the dry run started from; the client sends only the id, never flake.nix or a lock.
A restart forgets the previews, and the user runs the dry run again.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path

import httpx
from pydantic import BaseModel

from ..skills import SHARED_INPUTS, SkillsFlakeError, parse_skills_lock
from .client import BuilderClient, BuilderSystemMismatchError, BuilderUnavailableError
from .models import SkillPreview
from .skill_builds import is_skill_icon
from .skill_config import config_at_head, config_text, skill_entry
from .skill_updates import FetchCredentials
from .skills_head import SkillsFlakeAtHead, archive_skills, is_directory, skills_flake_at_head


class InstallRefusedError(Exception):
    """The install or uninstall cannot be made as asked; the message says why."""


class SkillNotListedError(LookupError):
    """skills/flake.nix lists no skill of that name."""


class DryRunFailedError(Exception):
    """The builder's dry run failed (fetching, locking or evaluating); the message is the end of its log."""


@dataclass(frozen=True, slots=True)
class SkillsChange:
    """The commit a dry run prepared, to make if skills/ at HEAD is still *base_tree*."""

    base_tree: str
    # Path in the repo to its new content; None removes the file or directory.
    files: dict[str, str | None]
    message: str


class PreviewedInstall(BaseModel):
    """What installing a skill would add, for the user to review before committing it by *id*."""

    id: str
    name: str
    skill: SkillPreview
    # The SKILL.md of its skill directory; None for helpers without one.
    skill_md: str | None
    # Settings without a default: the skill would fail to evaluate, so it is installed off until they are set.
    missing_settings: list[str]


class PreviewedUninstall(BaseModel):
    """What uninstalling a skill removes besides its input, for the user to confirm before committing it by *id*."""

    id: str
    name: str
    # Whether skills/config.json has an entry for it.
    config_entry: bool
    # skills/<name>/, where an override keeps its files; None without one.
    directory: str | None


class SkillInstalls:
    def __init__(self, builder: BuilderClient | None, fetch_credentials: FetchCredentials) -> None:
        self._builder = builder
        self._fetch_credentials = fetch_credentials
        # The latest preview of each repo with its id: a newer dry run replaces it, so nothing piles up.
        self._previews: dict[Path, tuple[str, SkillsChange]] = {}

    async def preview_install(self, repo_dir: Path, name: str, ref: str) -> PreviewedInstall:
        """A dry run of listing the flake *ref* as skill *name*; refused for a name skills/flake.nix already has."""
        head = await _head(repo_dir)
        if name in SHARED_INPUTS or any(skill.name == name for skill in head.skills):
            raise InstallRefusedError(f"skills/flake.nix already has an input {name}; pick another name.")
        try:
            result = await self._required_builder().install(
                await archive_skills(repo_dir, head.tree), name, ref, self._fetch_credentials(repo_dir)
            )
        except (httpx.HTTPError, BuilderSystemMismatchError) as exc:
            raise BuilderUnavailableError(f"The skill builder is unavailable: {exc}") from exc
        if result.preview is None:
            raise DryRunFailedError(result.log_tail)
        preview = result.preview
        _check_lock(preview.edit.lock)
        missing = sorted(setting for setting, declared in preview.skill.settings.items() if declared.default is None)
        files: dict[str, str | None] = {"skills/flake.nix": preview.edit.flake, "skills/flake.lock": preview.edit.lock}
        if missing:
            config = (await config_at_head(repo_dir)).values
            files["skills/config.json"] = config_text({**config, name: {**skill_entry(config, name), "enable": False}})
        icon = preview.skill.icon
        return PreviewedInstall(
            id=self._keep(repo_dir, SkillsChange(head.tree, files, f"✨ skills: install {name}")),
            name=name,
            skill=preview.skill.model_copy(update={"icon": icon if icon is not None and is_skill_icon(icon) else None}),
            skill_md=preview.skill_md,
            missing_settings=missing,
        )

    async def preview_uninstall(self, repo_dir: Path, name: str, *, overridden: bool) -> PreviewedUninstall:
        """A dry run of removing skill *name*, its entry in skills/config.json and its override's directory.

        A local skill is refused: its directory is the skill, and deleting it is a change to make in the repo. So is
        one its last build says is *overridden*: flake-edit edits inputs, not the Nix expression of `overrides`, and
        an override left without its input fails every skill. The dry run's evaluation catches that too, for a skill
        whose build is not known yet.
        """
        head = await _head(repo_dir)
        listed = next((skill for skill in head.skills if skill.name == name), None)
        if listed is None:
            raise SkillNotListedError(f"skills/flake.nix lists no skill {name}")
        if listed.directory is not None:
            raise InstallRefusedError(f"{name} is a local skill in skills/{listed.directory}; remove it in the repo.")
        if overridden:
            raise InstallRefusedError(
                f"{name} has an override in skills/flake.nix; remove overrides.{name} there first, then uninstall."
            )
        try:
            result = await self._required_builder().uninstall(
                await archive_skills(repo_dir, head.tree), name, self._fetch_credentials(repo_dir)
            )
        except (httpx.HTTPError, BuilderSystemMismatchError) as exc:
            raise BuilderUnavailableError(f"The skill builder is unavailable: {exc}") from exc
        if result.edit is None:
            raise DryRunFailedError(result.log_tail)
        _check_lock(result.edit.lock)
        files: dict[str, str | None] = {"skills/flake.nix": result.edit.flake, "skills/flake.lock": result.edit.lock}
        config = (await config_at_head(repo_dir)).values
        if name in config:
            files["skills/config.json"] = config_text(
                {other: entry for other, entry in config.items() if other != name}
            )
        directory = await _override_directory(repo_dir, head, name)
        if directory is not None:
            files[directory] = None
        return PreviewedUninstall(
            id=self._keep(repo_dir, SkillsChange(head.tree, files, f"🔥 skills: uninstall {name}")),
            name=name,
            config_entry=name in config,
            directory=directory,
        )

    def take(self, repo_dir: Path, preview_id: str) -> SkillsChange:
        """The change preview *preview_id* of *repo_dir* prepared, once: committing it uses it up."""
        kept = self._previews.get(repo_dir)
        if kept is None or kept[0] != preview_id:
            raise InstallRefusedError(
                "This preview is gone: a newer one replaced it, or the server restarted. Run it again."
            )
        del self._previews[repo_dir]
        return kept[1]

    def _keep(self, repo_dir: Path, change: SkillsChange) -> str:
        preview_id = secrets.token_urlsafe(16)
        self._previews[repo_dir] = (preview_id, change)
        return preview_id

    def _required_builder(self) -> BuilderClient:
        if self._builder is None:
            raise BuilderUnavailableError("No skill builder is configured (CARAPACE_BUILDER_URL).")
        return self._builder


async def _head(repo_dir: Path) -> SkillsFlakeAtHead:
    head = await skills_flake_at_head(repo_dir)
    if head is None:
        raise InstallRefusedError(
            "skills/flake.nix or its lock is missing or unreadable; the skill list says how to fix it."
        )
    return head


def _check_lock(lock: str) -> None:
    """Refuse a lock the server would not read: committed, it would leave the repo without skills."""
    try:
        parse_skills_lock(lock)
    except SkillsFlakeError as exc:
        raise InstallRefusedError(str(exc)) from exc


async def _override_directory(repo_dir: Path, head: SkillsFlakeAtHead, name: str) -> str | None:
    """skills/<name>/ at HEAD, unless a local skill's directory is in it: then it is not the override's to remove."""
    local = [str(skill.directory) for skill in head.skills if skill.directory is not None]
    if any(directory == name or directory.startswith(f"{name}/") for directory in local):
        return None
    return f"skills/{name}" if await is_directory(repo_dir, head.tree, name) else None

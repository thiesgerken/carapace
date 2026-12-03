"""skills/ of a knowledge repo at HEAD, read from Git objects for builds and update checks."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path

from ..git.store import trust_repo
from ..skills import ListedSkill, SkillsFlakeError, parse_skills_lock


@dataclass(frozen=True, slots=True)
class SkillsFlakeAtHead:
    """skills/ at HEAD, read from Git objects: Git and not the working tree, so everything describes HEAD.

    Shared by every caller while HEAD stays (see `_by_repo`), so it is immutable.
    """

    tree: str
    flake: str
    lock: str
    # skills/config.json, the values of the skills' settings; empty without one.
    config: str
    lock_text: str
    skills: tuple[ListedSkill, ...]
    # What is wrong with config.json that no skill's manifest reports, or None.
    config_error: str | None


# The last skills/ read per knowledge repo, with the commit it describes. read_skill and every turn's catalog ask,
# and reading it takes half a dozen git processes; one commit always reads the same, so only a new HEAD (a push,
# a pull, a commit by the server) reads again.
_by_repo: dict[Path, tuple[str, SkillsFlakeAtHead | None]] = {}


async def skills_flake_at_head(repo_dir: Path) -> SkillsFlakeAtHead | None:
    """None without a usable skills/flake.nix and lock at HEAD; the knowledge view says why."""
    commit = await object_id(repo_dir, "HEAD")
    if not commit:
        return None
    cached = _by_repo.get(repo_dir)
    if cached is not None and cached[0] == commit:
        return cached[1]
    head = await _skills_flake_at(repo_dir, commit)
    _by_repo[repo_dir] = (commit, head)
    return head


async def _skills_flake_at(repo_dir: Path, commit: str) -> SkillsFlakeAtHead | None:
    # By commit, not HEAD: a push landing meanwhile must not mix two commits into what is cached for one.
    tree = await object_id(repo_dir, f"{commit}:skills")
    flake = await object_id(repo_dir, f"{commit}:skills/flake.nix")
    lock = await object_id(repo_dir, f"{commit}:skills/flake.lock")
    if not (tree and flake and lock):
        return None
    config = await object_id(repo_dir, f"{commit}:skills/config.json")
    try:
        lock_text = (await _git(repo_dir, "cat-file", "blob", lock)).decode()
        skills = parse_skills_lock(lock_text)
    except (SkillsFlakeError, UnicodeDecodeError):
        return None
    config_error = unlisted_config_entries(await _git(repo_dir, "cat-file", "blob", config), skills) if config else None
    return SkillsFlakeAtHead(
        tree=tree,
        flake=flake,
        lock=lock,
        config=config,
        lock_text=lock_text,
        skills=tuple(skills),
        config_error=config_error,
    )


def unlisted_config_entries(config: bytes, skills: list[ListedSkill]) -> str | None:
    """Entries of config.json for skills that skills/flake.nix does not list, as a message, or None.

    skillsFlake ignores them so that a skill dropped from the flake does not fail every other one; they are
    still a mistake, so the server says so.
    """
    try:
        values = json.loads(config)
    except (json.JSONDecodeError, UnicodeDecodeError):
        # Every skill's manifest fails on it, with Nix's message.
        return None
    if not isinstance(values, dict):
        return None
    unlisted = sorted(set(values) - {skill.name for skill in skills})
    if not unlisted:
        return None
    return (
        f"skills/config.json has entries for {', '.join(unlisted)}, which skills/flake.nix does not list: "
        "remove them, or list the skills again."
    )


async def archive_skills(repo_dir: Path, tree: str, *paths: str) -> bytes:
    """The skills/ tree *tree*, or only *paths* of it, as the tar archive the builder takes."""
    # Literal: a directory name like `*` would otherwise glob in more than the key covers.
    return await _git(repo_dir, "--literal-pathspecs", "archive", tree, "--", *paths)


async def object_id(repo_dir: Path, spec: str) -> str:
    """The Git object *spec* names, or empty when it does not exist."""
    process = await asyncio.create_subprocess_exec(
        "git",
        *trust_repo(repo_dir),
        "-C",
        str(repo_dir),
        "rev-parse",
        "--verify",
        "--quiet",
        spec,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await process.communicate()
    return stdout.decode().strip() if process.returncode == 0 else ""


async def read_blob(repo_dir: Path, blob: str) -> bytes:
    """The content of the Git blob *blob*."""
    return await _git(repo_dir, "cat-file", "blob", blob)


async def is_directory(repo_dir: Path, tree: str, path: str) -> bool:
    """Whether *path* is a directory in the Git tree *tree*."""
    entry = await object_id(repo_dir, f"{tree}:{path}")
    return bool(entry) and (await _git(repo_dir, "cat-file", "-t", entry)).decode().strip() == "tree"


async def _git(repo_dir: Path, *args: str) -> bytes:
    process = await asyncio.create_subprocess_exec(
        "git",
        *trust_repo(repo_dir),
        "-C",
        str(repo_dir),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {repo_dir}: {stderr.decode(errors='replace').strip()}")
    return stdout

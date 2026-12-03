"""Read-only browsing of the per-user knowledge repo working tree."""

from __future__ import annotations

import asyncio
import json
import re
from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from loguru import logger
from pydantic import BaseModel, Field

from ..api_keys import Access, Scope
from ..artifacts import artifact_index, artifact_title, is_artifact_slug
from ..auth import UserIdentity
from ..builder.client import BuilderUnavailableError
from ..builder.models import FlakeRef, SkillName
from ..builder.skill_builds import BuildState, RetryRefusedError, SkillBuild, SkillBuilds, SkillCommand
from ..builder.skill_config import (
    ConfigRefusedError,
    ConfigValue,
    config_at_head,
    config_text,
    skill_entry,
    with_skill_entry,
)
from ..builder.skill_installs import (
    DryRunFailedError,
    InstallRefusedError,
    PreviewedInstall,
    PreviewedUninstall,
    SkillNotListedError,
)
from ..builder.skill_updates import UpdateRefusedError, UpdateState
from ..builder.skills_head import SkillsFlakeAtHead, object_id, skills_flake_at_head
from ..credentials import CredentialBackendError
from ..git.store import ConcurrentChangeError, GitStore
from ..knowledge import contained_target
from ..models.credentials import CredentialEntry, CredentialEntryType
from ..models.git import FileCommit
from ..session.manager import SessionManager
from ..session.sent_files import INLINE_MIME_TYPES, guess_mime
from ..skills import ListedSkill, OriginLink, SkillsFlakeError, read_skills_flake
from .artifact_rendering import artifact_headers
from .auth import AuthContext, current_auth_context, require, require_browser_session
from .state import server_module

server = server_module()

router = APIRouter()

# Files above this size are download-only: the browser inlines contents into the
# listing response, and huge blobs would bloat it for no benefit.
MAX_INLINE_TEXT_BYTES = 1024 * 1024

README_NAMES = frozenset({"readme.md", "readme"})


def read_text_content(target: Path, size: int) -> str | None:
    """Decode *target* as UTF-8 text, or return ``None`` if binary or too large.

    Same heuristic git uses: a NUL byte means binary. UTF-8 decoding catches the
    rest, so extensionless files (``.gitignore``, ``Dockerfile``) read as text.
    """
    if size > MAX_INLINE_TEXT_BYTES:
        return None
    data = target.read_bytes()
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


class KnowledgeEntry(BaseModel):
    name: str
    type: Literal["file", "dir"]
    size: int | None = None
    # Files only: mtime of the working-tree file. A checkout or pull rewrites it, so
    # it is only the fallback for entries `commit` does not cover (uncommitted files).
    modified: datetime | None = None
    # Newest commit touching this entry; None for uncommitted paths.
    commit: FileCommit | None = None
    # Recognized directory conventions get a `kind` plus a human label the client
    # renders where a file would show its size.
    kind: Literal["session", "skill", "artifact"] | None = None
    label: str | None = None
    session_id: str | None = None
    shared: bool = False


def session_archive_entry(directory: Path, root: Path) -> tuple[str | None, str] | None:
    """Return ``(title, session_id)`` if *directory* is a session archive, else ``None``.

    Detection is by the ``conversation.json`` marker rather than the path layout,
    so it survives a reconfigured ``path_prefix``. Title may be None for untitled
    (or private, never-titled) sessions; the session id is always the dir name.
    """
    archive = contained_target(directory / "conversation.json", root)
    if archive is None or not archive.is_file():
        return None
    # ponytail: parses the whole archive (up to MAX_INLINE_TEXT_BYTES) for one field,
    # since "session" sorts last in the JSON. Cache by (path, mtime) if listing a
    # month of sessions ever gets slow. The cap matters: this runs for every subdir
    # of a listing, on files a pushing client controls the size of.
    if archive.stat().st_size > MAX_INLINE_TEXT_BYTES:
        return None
    try:
        payload = json.loads(archive.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        # The repo is user-writable; a hand-mangled archive must not break browsing.
        logger.debug(f"Ignoring unreadable session archive {archive}: {exc}")
        return None
    session = payload.get("session") if isinstance(payload, dict) else None
    if not isinstance(session, dict):
        return None
    title = session.get("title")
    session_id = session.get("session_id")
    return (title if isinstance(title, str) and title.strip() else None), (
        session_id if isinstance(session_id, str) and session_id else directory.name
    )


class KnowledgeSkillBuild(BaseModel):
    """How the skill is built at HEAD; uncommitted edits are not built."""

    state: BuildState
    key: str
    commands: dict[str, SkillCommand]
    # Why it failed or is unavailable: the end of the build log, or what went wrong before it.
    log_tail: str
    # The catalog line from the manifest; None while building or when the manifest does not evaluate.
    description: str | None
    # mkSkill's icon: one emoji or `lucide:<name>`; None without one, and when description is None.
    icon: str | None
    # Whether skills/flake.nix adjusts the skill with an override.
    overridden: bool


class KnowledgeSkillUpdate(BaseModel):
    state: UpdateState
    available_rev: str | None
    available_at: datetime | None
    detail: str


class KnowledgeSkillOriginLink(BaseModel):
    """Where a browser shows a skill's source, with the short label the UI links (see skills.OriginLink)."""

    url: str
    label: str
    dir: str | None
    ref: str | None


class KnowledgeSkillRepo(BaseModel):
    """The repository a skill comes from, whatever ref or subdirectory (see skills.SkillRepo); the list groups by it."""

    label: str
    url: str | None


class KnowledgeSkillSource(BaseModel):
    """A skill skills/flake.nix lists at HEAD: where it comes from, and the last update check's verdict."""

    name: str
    # The skill's directory in the repo, for a local skill.
    path: str | None
    origin: str
    origin_link: KnowledgeSkillOriginLink | None
    # None for a local skill.
    source: KnowledgeSkillRepo | None
    locked_rev: str | None
    locked_at: datetime | None
    # None until a check covered it.
    update: KnowledgeSkillUpdate | None
    # Whether skills/flake.nix adjusts the skill with an override, as its last build says.
    overridden: bool
    # The catalog line its last readable build read; None before one, and for a skill that is off.
    description: str | None
    # mkSkill's icon from the same build: one emoji or `lucide:<name>`.
    icon: str | None


class KnowledgeSkillDetail(BaseModel):
    """Everything about one skill skills/flake.nix lists at HEAD, for its page."""

    name: str
    origin: str
    origin_link: KnowledgeSkillOriginLink | None
    locked_rev: str | None
    locked_at: datetime | None
    update: KnowledgeSkillUpdate | None
    # A `path:` input of skills/flake.nix, which uninstalling refuses.
    local: bool
    # The skill's directory in the repo: a local skill's own, or skills/<name>/ with an override's files.
    path: str | None
    build: KnowledgeSkillBuild
    # What the build read from the skill directory; None and empty while building or after a build that
    # failed before reading it.
    skill_md: str | None
    skill_files: list[str]


class KnowledgeSkillSources(BaseModel):
    skills: list[KnowledgeSkillSource]
    checked_at: datetime | None
    checking: bool
    # Why the last check could not run at all (no builder, builder unreachable).
    check_error: str | None
    # A mistake in skills/config.json that no single skill reports (entries of skills that are not listed).
    config_error: str | None
    # Why the repo has no skills (skills/flake.nix or its lock unusable), with the fix.
    skills_error: str | None


class ArtifactSession(BaseModel):
    session_id: str
    title: str | None = None


class KnowledgeArtifact(BaseModel):
    slug: str
    title: str
    created_in: ArtifactSession | None = None
    updated_in: ArtifactSession | None = None


class KnowledgeDirListing(BaseModel):
    type: Literal["dir"] = "dir"
    path: str
    entries: list[KnowledgeEntry]
    # Recognized directory conventions: an artifact renders as itself, a listed skill's directory links to
    # the skill's page under its attribute name in skills/flake.nix.
    kind: Literal["skill", "artifact"] | None = None
    skill: str | None = None
    # The directory's README, rendered below the listing.
    doc_name: str | None = None
    doc: str | None = None
    artifact: KnowledgeArtifact | None = None
    # On the root and skills/: why the repo has no skills (skills/flake.nix or its lock unusable), with the fix.
    skills_error: str | None = None


class KnowledgeFileInfo(BaseModel):
    type: Literal["file"] = "file"
    path: str
    name: str
    size: int
    mime: str
    # Decoded contents for text files within MAX_INLINE_TEXT_BYTES; None for binary
    # or oversized files, which the client offers as a download instead.
    content: str | None = None
    artifact: KnowledgeArtifact | None = None


def resolve_target(root: Path, raw_path: str) -> Path:
    """Resolve *raw_path* inside an already-resolved *root*, rejecting traversal and ``.git``."""
    target = contained_target(root / raw_path, root) if raw_path else root
    if target is None:
        raise HTTPException(status_code=404, detail="Not found")
    return target


def validate_artifact_slug(slug: str) -> None:
    if not is_artifact_slug(slug):
        raise HTTPException(status_code=404, detail="Not found")


def resolve_artifact_index(root: Path, slug: str) -> Path:
    target = artifact_index(root, slug)
    if target is None:
        raise HTTPException(status_code=404, detail="Not found")
    return target


def artifact_info(target: Path, root: Path) -> KnowledgeArtifact | None:
    parts = target.relative_to(root).parts
    if len(parts) not in {2, 3} or parts[0] != "artifacts":
        return None
    if len(parts) == 3 and parts[2] != "index.html":
        return None
    slug = parts[1]
    try:
        index = resolve_artifact_index(root, slug)
    except HTTPException:
        return None
    return KnowledgeArtifact(slug=slug, title=artifact_title(index) or slug)


def listed_skill_dirs(root: Path) -> tuple[dict[Path, str], str | None]:
    """Directory -> name of each skill skills/flake.nix lists, or why the repo has no skills.

    A local skill's directory is its own; a skill from elsewhere may keep an override's files in skills/<name>/,
    unless a local skill's directory already has that name.
    """
    try:
        listed = read_skills_flake(root / "skills")
    except SkillsFlakeError as exc:
        return {}, str(exc)
    # Resolved, as the entries they are matched against are.
    skills = root / "skills"
    overrides = {(skills / skill.name).resolve(): skill.name for skill in listed if skill.directory is None}
    local = {(skills / skill.directory).resolve(): skill.name for skill in listed if skill.directory is not None}
    return overrides | local, None


def build_entry(child: Path, root: Path, skill_dirs: dict[Path, str]) -> KnowledgeEntry:
    resolved = contained_target(child, root)
    if resolved is None:
        # Dangling or escaping symlink: name it, but never read through it.
        return KnowledgeEntry(name=child.name, type="file")
    if not resolved.is_dir():
        stat = resolved.stat()
        return KnowledgeEntry(
            name=child.name,
            type="file",
            size=stat.st_size,
            modified=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
        )
    relative = resolved.relative_to(root).parts
    if len(relative) == 2 and relative[0] == "artifacts":
        index = contained_target(resolved / "index.html", resolved)
        if index is not None and index.is_file():
            return KnowledgeEntry(name=child.name, type="dir", kind="artifact", label=artifact_title(index))
    archive = session_archive_entry(resolved, root)
    if archive is not None:
        title, session_id = archive
        return KnowledgeEntry(name=child.name, type="dir", kind="session", label=title, session_id=session_id)
    if resolved in skill_dirs:
        return KnowledgeEntry(name=child.name, type="dir", kind="skill")
    return KnowledgeEntry(name=child.name, type="dir")


def find_readme(target: Path, entries: list[KnowledgeEntry], root: Path) -> Path | None:
    """Pick the directory's README, matched case-insensitively against the listing."""
    for entry in entries:
        if entry.type == "file" and entry.name.lower() in README_NAMES:
            return contained_target(target / entry.name, root)
    return None


def inline_readme(target: Path, entries: list[KnowledgeEntry], listing: KnowledgeDirListing, root: Path) -> None:
    """Attach the directory's README, so the browser needs no second request."""
    readme = find_readme(target, entries, root)
    if readme is None or not readme.is_file():
        return
    raw = read_text_content(readme, readme.stat().st_size)
    if raw is not None:
        listing.doc_name = readme.name
        listing.doc = raw


def list_dir(root: Path, target: Path) -> KnowledgeDirListing:
    # `.git` is filtered by name here rather than left to contained_target, which would
    # report it as an unreadable entry instead of hiding it.
    skill_dirs, skills_error = listed_skill_dirs(root)
    entries = [build_entry(child, root, skill_dirs) for child in target.iterdir() if child.name != ".git"]
    entries.sort(key=lambda e: (e.type != "dir", e.name.casefold()))
    rel = target.relative_to(root)
    artifact = artifact_info(target, root)
    listing = KnowledgeDirListing(
        path="" if rel == Path() else rel.as_posix(),
        entries=entries,
        artifact=artifact,
        kind="artifact" if artifact else None,
    )
    if artifact is None:
        inline_readme(target, entries, listing, root)
        listing.skill = skill_dirs.get(target)
        listing.kind = "skill" if listing.skill is not None else None
    if rel in (Path(), Path("skills")):
        listing.skills_error = skills_error
    return listing


async def attach_commits(git_store: GitStore, listing: KnowledgeDirListing) -> None:
    """Fill in each entry's newest commit. Silent no-op on a repo without commits."""
    commits = await git_store.last_commits(listing.path)
    if not commits:
        return
    for entry in listing.entries:
        entry.commit = commits.get(entry.name)


def artifact_session(session_id: str, session_mgr: SessionManager, owner: str) -> ArtifactSession:
    reference = ArtifactSession(session_id=session_id)
    try:
        owned = session_mgr.is_owned_by(session_id, owner)
    except FileNotFoundError:
        return reference
    if owned:
        state = session_mgr.load_state(session_id)
        reference.title = state.title if state is not None else None
    return reference


async def attach_artifact_sessions(
    artifact: KnowledgeArtifact, git_store: GitStore, session_mgr: SessionManager, owner: str
) -> None:
    history = await git_store.session_history(f"artifacts/{artifact.slug}/index.html")
    if history is None:
        return
    created, updated = history
    artifact.created_in = artifact_session(created, session_mgr, owner)
    if updated != created:
        artifact.updated_in = artifact_session(updated, session_mgr, owner)


async def head_build(builds: SkillBuilds, repo_dir: Path, name: str) -> SkillBuild | None:
    """The build of skill *name* at HEAD; looking starts the build of a key that has no result yet."""
    return next((build for build in await builds.ensure_built(repo_dir) if build.skill == name), None)


def build_view(build: SkillBuild) -> KnowledgeSkillBuild:
    return KnowledgeSkillBuild(
        state=build.state,
        key=build.key,
        commands=build.commands,
        log_tail=build.detail,
        description=build.description,
        icon=build.icon,
        overridden=build.overridden,
    )


@router.post("/knowledge/skills/{name}/build/retry")
async def retry_skill_build(
    user: Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.write))],
    name: str,
) -> KnowledgeSkillBuild:
    root = server._knowledge_repo_registry.get_for_user(user.username).knowledge_dir.resolve()
    try:
        await server._skill_builds.retry(root, name)
    except RetryRefusedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    build = await head_build(server._skill_builds, root, name)
    assert build is not None, "retry() accepted a skill that ensure_built() does not list"
    return build_view(build)


def origin_link_view(link: OriginLink | None) -> KnowledgeSkillOriginLink | None:
    return KnowledgeSkillOriginLink(**asdict(link)) if link is not None else None


def last_update(builds: SkillBuilds, repo_dir: Path, name: str) -> KnowledgeSkillUpdate | None:
    """The last update check's verdict on skill *name*; None until a check covered it."""
    check = builds.updates.latest(repo_dir)
    result = check.skills.get(name) if check is not None else None
    return KnowledgeSkillUpdate(**asdict(result)) if result is not None else None


async def skill_sources(builds: SkillBuilds, repo_dir: Path) -> KnowledgeSkillSources:
    head = await skills_flake_at_head(repo_dir)
    updates = builds.updates
    check = updates.latest(repo_dir)
    skills = [
        KnowledgeSkillSource(
            name=skill.name,
            path=f"skills/{skill.directory}" if skill.directory is not None else None,
            origin=skill.origin,
            origin_link=origin_link_view(skill.origin_link),
            source=KnowledgeSkillRepo(**asdict(skill.source)) if skill.source is not None else None,
            locked_rev=skill.locked_rev,
            locked_at=skill.locked_at,
            update=last_update(builds, repo_dir, skill.name),
            # As known now; GET /knowledge/skills refreshes it first.
            overridden=(build := builds.readable(repo_dir, skill.name)) is not None and build.overridden,
            description=build.description if build is not None else None,
            icon=build.icon if build is not None else None,
        )
        for skill in (head.skills if head is not None else [])
    ]
    return KnowledgeSkillSources(
        skills=skills,
        checked_at=check.checked_at if check is not None else None,
        checking=updates.running(repo_dir),
        check_error=(check.error or None) if check is not None else None,
        config_error=head.config_error if head is not None else None,
        # From the working tree, as the Knowledge browser reads it: skills_flake_at_head says only that HEAD has no
        # usable flake, not why.
        skills_error=listed_skill_dirs(repo_dir)[1],
    )


@router.get("/knowledge/skills")
async def list_skill_sources(
    user: Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.read))],
) -> KnowledgeSkillSources:
    root = server._knowledge_repo_registry.get_for_user(user.username).knowledge_dir.resolve()
    # After a restart nothing is known of the builds: without the refresh, the first list after it would show
    # no descriptions or icons. A slow builder only leaves them out.
    await server._skill_builds.refresh(root)
    return await skill_sources(server._skill_builds, root)


@router.post("/knowledge/skills/updates/check")
async def check_skill_updates(
    user: Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.write))],
) -> KnowledgeSkillSources:
    """Start an update check of the user's skills; poll `GET /knowledge/skills` until `checking` is false."""
    root = server._knowledge_repo_registry.get_for_user(user.username).knowledge_dir.resolve()
    server._skill_builds.updates.start(root)
    return await skill_sources(server._skill_builds, root)


def commit_author(user: UserIdentity) -> str:
    """The user as a commit author. Without `<` and `>`, which would turn --author into a search pattern."""
    name = re.sub("[<>]", "", user.display_name or user.username)
    email = re.sub("[<>]", "", user.email or f"{user.username}@carapace")
    return f"{name} <{email}>"


class KnowledgeSkillUpdateRequest(BaseModel):
    names: list[str] = Field(min_length=1)


# One skill change (update, install, uninstall) at a time per knowledge repo: a second one would only find skills/
# changed under it and fail late.
_update_locks: defaultdict[Path, asyncio.Lock] = defaultdict(asyncio.Lock)


@router.post("/knowledge/skills/update")
async def update_skills(
    request: KnowledgeSkillUpdateRequest,
    user: Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.write))],
) -> KnowledgeSkillSources:
    """Commit the updates the last check found for the skills *names* in one commit, then push and build as after
    a sandbox push. Answers 409 at once while another update of the repo runs.

    The user acts, so the commit is theirs and skips the sentinel.
    """
    handle = server._knowledge_repo_registry.get_for_user(user.username)
    root = handle.knowledge_dir.resolve()
    lock = _update_locks[root]
    if lock.locked():
        raise HTTPException(status_code=409, detail="Another skill update is running; try again when it is done.")
    async with lock:
        try:
            pending = await server._skill_builds.updates.pending_update(root, request.names)
            commit = await handle.git_store.commit_replacing(
                {"skills/flake.lock": pending.lock_text},
                unchanged={"skills": pending.base_tree},
                message=pending.message,
                author=commit_author(user),
            )
        except (UpdateRefusedError, ConcurrentChangeError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        # The tree of this commit, not of HEAD: a push landing in between must still get its own check.
        server._skill_builds.updates.mark_applied(root, request.names, await object_id(root, f"{commit}:skills"))
        # Builds start in the background: the lock covers the commit and the push, not the builds.
        await server._after_push(user.username)
    return await skill_sources(server._skill_builds, root)


class SkillInstallRequest(BaseModel):
    ref: FlakeRef
    # The attribute in skills/flake.nix, which names the skill everywhere.
    name: SkillName


_INSTALL_ERROR_STATUS: dict[type[Exception], int] = {
    SkillNotListedError: 404,
    InstallRefusedError: 409,
    ConfigRefusedError: 409,
    DryRunFailedError: 422,
    BuilderUnavailableError: 503,
}


def _install_error(exc: Exception) -> HTTPException:
    return HTTPException(status_code=_INSTALL_ERROR_STATUS[type(exc)], detail=str(exc))


# Install and uninstall take a browser session: an API key with knowledge:write, such as carapace-cli's in a
# sandbox, would otherwise let the agent list a skill past the sentinel.
@router.post("/knowledge/skills/install/preview")
async def preview_skill_install(
    request: SkillInstallRequest,
    user: Annotated[UserIdentity, Depends(require_browser_session)],
) -> PreviewedInstall:
    """A dry run of listing the flake *ref* as skill *name*: what the skill declares, to commit by the preview's id.

    A failed dry run (fetch, lock, evaluation) answers 422 with the end of the builder's log.
    """
    root = server._knowledge_repo_registry.get_for_user(user.username).knowledge_dir.resolve()
    try:
        return await server._skill_installs.preview_install(root, request.name, request.ref)
    except tuple(_INSTALL_ERROR_STATUS) as exc:
        raise _install_error(exc) from exc


@router.post("/knowledge/skills/{name}/uninstall/preview")
async def preview_skill_uninstall(
    name: str,
    user: Annotated[UserIdentity, Depends(require_browser_session)],
) -> PreviewedUninstall:
    """A dry run of removing skill *name*: what goes with it, to commit by the preview's id. A local or overridden
    skill is 409."""
    root = server._knowledge_repo_registry.get_for_user(user.username).knowledge_dir.resolve()
    # Looking at the head first, so `readable` knows the skill even before the list or its page was opened.
    await server._skill_builds.ensure_built(root)
    build = server._skill_builds.readable(root, name)
    try:
        return await server._skill_installs.preview_uninstall(
            root, name, overridden=build is not None and build.overridden
        )
    except tuple(_INSTALL_ERROR_STATUS) as exc:
        raise _install_error(exc) from exc


@router.post("/knowledge/skills/previews/{preview_id}/commit")
async def commit_skill_preview(
    preview_id: str,
    user: Annotated[UserIdentity, Depends(require_browser_session)],
) -> KnowledgeSkillSources:
    """Commit what an install or uninstall preview prepared, as the user and past the sentinel, then push and build
    as after a sandbox push. Refused if skills/ changed since the preview, and while a skill update runs.
    """
    handle = server._knowledge_repo_registry.get_for_user(user.username)
    root = handle.knowledge_dir.resolve()
    lock = _update_locks[root]
    if lock.locked():
        raise HTTPException(status_code=409, detail="Another skill change is running; try again when it is done.")
    async with lock:
        try:
            change = server._skill_installs.take(root, preview_id)
            await handle.git_store.commit_replacing(
                change.files,
                unchanged={"skills": change.base_tree},
                message=change.message,
                author=commit_author(user),
            )
        except (InstallRefusedError, ConcurrentChangeError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await server._after_push(user.username)
    return await skill_sources(server._skill_builds, root)


class KnowledgeSkillSetting(BaseModel):
    name: str
    type: Literal["str", "int", "bool"]
    description: str
    default: ConfigValue | None
    # From skills/config.json; None when it sets none.
    value: ConfigValue | None
    # Neither a value nor a default: the skill fails to evaluate until one is set.
    missing: bool


class KnowledgeSkillCredential(BaseModel):
    name: str
    type: str
    description: str
    # The vault path config.json binds it to; None while unbound, which refuses the commands that need it.
    binding: str | None


class KnowledgeSkillConfig(BaseModel):
    name: str
    enabled: bool
    state: BuildState
    # Why the skill failed to evaluate or build, Nix's word on the values included.
    detail: str
    # None while the skill's declarations are not known yet (building, or a package that does not evaluate).
    settings: list[KnowledgeSkillSetting] | None
    credentials: list[KnowledgeSkillCredential] | None


class KnowledgeSkillsConfig(BaseModel):
    # The Git id of skills/config.json at HEAD ("" without one); a change names it as its base.
    base: str
    skills: list[KnowledgeSkillConfig]


class SkillConfigChange(BaseModel):
    base: str
    enable: bool
    # None resets a setting to its default and unbinds a credential slot.
    settings: dict[str, ConfigValue | None] = {}
    credentials: dict[str, str | None] = {}


async def skills_config(builds: SkillBuilds, repo_dir: Path) -> KnowledgeSkillsConfig:
    """Every skill skills/flake.nix lists at HEAD with what it declares and what config.json sets."""
    head = await config_at_head(repo_dir)
    skills: list[KnowledgeSkillConfig] = []
    for build in await builds.ensure_built(repo_dir):
        entry = skill_entry(head.values, build.skill)
        values = entry.get("settings", {})
        bindings = entry.get("credentials", {})
        declarations = builds.declarations(repo_dir, build)
        settings = (
            None
            if declarations is None
            else [
                KnowledgeSkillSetting(
                    name=name,
                    type=declaration.type,
                    description=declaration.description,
                    default=declaration.default,
                    value=values.get(name),
                    missing=name not in values and declaration.default is None,
                )
                for name, declaration in sorted(declarations.settings.items())
            ]
        )
        credentials = (
            None
            if declarations is None
            else [
                KnowledgeSkillCredential(
                    name=slot,
                    type=declaration.type,
                    description=declaration.description,
                    binding=bindings.get(slot),
                )
                for slot, declaration in sorted(declarations.credentials.items())
            ]
        )
        skills.append(
            KnowledgeSkillConfig(
                name=build.skill,
                enabled=entry.get("enable", True) is not False,
                state=build.state,
                detail=build.detail if build.state == "failed" else "",
                settings=settings,
                credentials=credentials,
            )
        )
    return KnowledgeSkillsConfig(base=head.blob, skills=skills)


@router.get("/knowledge/skills/config")
async def get_skills_config(
    user: Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.read))],
) -> KnowledgeSkillsConfig:
    root = server._knowledge_repo_registry.get_for_user(user.username).knowledge_dir.resolve()
    try:
        return await skills_config(server._skill_builds, root)
    except ConfigRefusedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def skill_directory(repo_dir: Path, head: SkillsFlakeAtHead, skill: ListedSkill) -> str | None:
    """The skill's directory in the repo: a local skill's own, else skills/<name>/ if an override keeps files there."""
    if skill.directory is not None:
        return f"skills/{skill.directory}"
    return f"skills/{skill.name}" if await object_id(repo_dir, f"{head.tree}:{skill.name}") else None


async def skill_detail(builds: SkillBuilds, repo_dir: Path, name: str) -> KnowledgeSkillDetail | None:
    """Skill *name* as skills/flake.nix lists it at HEAD; None for a name it does not list."""
    head = await skills_flake_at_head(repo_dir)
    if head is None:
        return None
    listed = next((skill for skill in head.skills if skill.name == name), None)
    if listed is None:
        return None
    build = await head_build(builds, repo_dir, name)
    if build is None:
        return None
    return KnowledgeSkillDetail(
        name=name,
        origin=listed.origin,
        origin_link=origin_link_view(listed.origin_link),
        locked_rev=listed.locked_rev,
        locked_at=listed.locked_at,
        update=last_update(builds, repo_dir, name),
        local=listed.directory is not None,
        path=await skill_directory(repo_dir, head, listed),
        build=build_view(build),
        skill_md=build.skill_md,
        skill_files=build.skill_files,
    )


# After /knowledge/skills/config, which would otherwise read as the page of a skill named "config".
@router.get("/knowledge/skills/{name}")
async def get_skill(
    name: str,
    user: Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.read))],
) -> KnowledgeSkillDetail:
    """One skill by name; looking starts the build of a key that has no result yet."""
    root = server._knowledge_repo_registry.get_for_user(user.username).knowledge_dir.resolve()
    detail = await skill_detail(server._skill_builds, root, name)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"skills/flake.nix lists no skill {name}")
    return detail


@router.put("/knowledge/skills/{name}/config")
async def put_skill_config(
    name: str,
    change: SkillConfigChange,
    user: Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.write))],
    auth: Annotated[AuthContext, Depends(current_auth_context)],
) -> KnowledgeSkillsConfig:
    """Commit *name*'s entry in skills/config.json as the user, then push and evaluate as after a sandbox push.

    *base* is the config.json the form was made from: anything committed since is not overwritten. Binding a
    credential slot takes a browser session: an API key, such as the one carapace-cli has in a sandbox, would
    otherwise hand a skill any vault entry without the sentinel seeing it.
    """
    if change.credentials and auth.grants is not None:
        raise HTTPException(
            status_code=403, detail="Binding a credential slot needs a browser session, not an API key."
        )
    handle = server._knowledge_repo_registry.get_for_user(user.username)
    root = handle.knowledge_dir.resolve()
    builds = server._skill_builds
    try:
        head = await config_at_head(root)
        if change.base != head.blob:
            raise ConcurrentChangeError("skills/config.json changed since this form was loaded; reload it.")
        build = next((build for build in await builds.ensure_built(root) if build.skill == name), None)
        if build is None:
            raise HTTPException(status_code=404, detail=f"skills/flake.nix lists no skill {name}")
        config = with_skill_entry(
            head.values,
            name,
            enable=change.enable,
            settings=change.settings,
            credentials=change.credentials,
            declarations=builds.declarations(root, build),
        )
        # By content: a save that changes nothing makes no commit, also where config.json is missing.
        changed = config != head.values
        if changed:
            await handle.git_store.commit_replacing(
                {"skills/config.json": config_text(config)},
                unchanged={"skills/config.json": head.blob},
                message=f"🔧 skills: configure {name}",
                author=commit_author(user),
            )
    except ConfigRefusedError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ConcurrentChangeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if changed:
        await server._after_push(user.username)
    return await skills_config(builds, root)


# A shorter query matches most of the vault, and the browser is never handed the whole vault.
MIN_CREDENTIAL_QUERY = 2
MAX_CREDENTIAL_HITS = 20
# An OAuth slot binds the secure note that holds the OAuth state, a secret slot mostly a login's password.
_SLOT_PREFERRED_TYPE: dict[str, CredentialEntryType] = {"oauth": "secure_note", "secret": "login"}


@router.get("/knowledge/credentials")
async def search_credentials(
    user: Annotated[UserIdentity, Depends(require_browser_session)],
    slot: Literal["secret", "oauth"],
    q: str = "",
) -> list[CredentialEntry]:
    """The user's password-manager entries matching *q*, to bind a skill's credential slot: metadata, no values.

    Entries of the type *slot* usually binds come first; none is left out for its type. No sentinel review, unlike
    the sandbox's listing, since the user asks about their own vault; so a browser session only, never an API key
    that may sit in a sandbox.
    """
    query = q.strip()
    if len(query) < MIN_CREDENTIAL_QUERY:
        return []
    registry = await server._credential_registry_for_user(user.username)
    try:
        entries = await registry.search_entries(query)
    except CredentialBackendError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    preferred = _SLOT_PREFERRED_TYPE[slot]
    # Untyped entries (a secrets file's) rank with the preferred ones: they may be either, and would otherwise drop
    # out under the cap. A stable sort, so within each group the backends' own order stays.
    return sorted(entries, key=lambda entry: entry.type not in (preferred, None))[:MAX_CREDENTIAL_HITS]


@router.get("/knowledge/credentials/{vault_path:path}")
async def get_credential(
    vault_path: str,
    user: Annotated[UserIdentity, Depends(require_browser_session)],
) -> CredentialEntry:
    """The entry a credential slot binds, so the form shows its name; a browser session only, as the search."""
    registry = await server._credential_registry_for_user(user.username)
    try:
        return await registry.fetch_entry(vault_path)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"No credential {vault_path} in your backends") from exc
    except CredentialBackendError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/knowledge/browse", response_model=None)
@router.get("/knowledge/browse/{path:path}", response_model=None)
async def browse_knowledge(
    user: Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.read))],
    path: str = "",
    raw: Annotated[bool, Query()] = False,
    download: Annotated[bool, Query()] = False,
) -> KnowledgeDirListing | KnowledgeFileInfo | FileResponse:
    handle = server._knowledge_repo_registry.get_for_user(user.username)
    root = handle.knowledge_dir.resolve()
    if not root.is_dir():
        return KnowledgeDirListing(path="", entries=[])
    target = resolve_target(root, path)
    if target.is_dir():
        listing = list_dir(root, target)
        if listing.artifact is not None:
            await attach_artifact_sessions(
                listing.artifact, handle.git_store, server._engine.session_mgr, user.username
            )
        else:
            await attach_commits(handle.git_store, listing)
        if any(entry.kind == "artifact" for entry in listing.entries):
            shared = server._artifact_share_store.shared_slugs(user.username)
            for entry in listing.entries:
                entry.shared = entry.kind == "artifact" and entry.name in shared
        return listing
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    rel = target.relative_to(root).as_posix()
    if raw or download:
        mime = guess_mime(target.name)
        # Repo contents come from a sandboxed agent's `git push`, and this is served
        # from the app origin under a cookie session. Only images render inline (the
        # browser's <img>); a pushed .html or .svg would otherwise run script here.
        inline = raw and mime in INLINE_MIME_TYPES
        return FileResponse(
            target,
            media_type=mime if inline else "application/octet-stream",
            filename=target.name,
            content_disposition_type="inline" if inline else "attachment",
        )
    size = target.stat().st_size
    mime = guess_mime(target.name)
    artifact = artifact_info(target, root)
    if artifact is not None:
        await attach_artifact_sessions(artifact, handle.git_store, server._engine.session_mgr, user.username)
    return KnowledgeFileInfo(
        path=rel,
        name=target.name,
        size=size,
        mime=mime,
        # Only the types the client renders as an <img> skip their contents; anything
        # else it cannot display (an SVG, say) is still worth showing as source.
        content=None if mime in INLINE_MIME_TYPES else read_text_content(target, size),
        artifact=artifact,
    )


@router.get("/artifacts/{slug}")
async def render_artifact(
    user: Annotated[UserIdentity, Depends(require(Scope.knowledge, Access.read))],
    slug: str,
) -> FileResponse:
    handle = server._knowledge_repo_registry.get_for_user(user.username)
    target = resolve_artifact_index(handle.knowledge_dir.resolve(), slug)
    # Chat references reload this route after every push; revalidating keeps them on the current version.
    headers = {**artifact_headers(), "Cache-Control": "no-cache"}
    return FileResponse(target, media_type="text/html", headers=headers)

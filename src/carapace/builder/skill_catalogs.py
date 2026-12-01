"""Skill catalogs: skills flakes to discover skills in, listed in skills/catalogs.json.

A catalog is a flake reference to a flake written with `skillsFlake`, so every knowledge repo's skills/ is one. The
builder reads what a catalog lists (nix.read_catalog); the server keeps the result per catalog in memory, tied to the
catalog's locked version, and reads it again once a day, on request and when a catalog is added. Installing one of
its skills goes through the install preview (skill_installs.py) with the reference worked out here.
"""

from __future__ import annotations

import asyncio
import json
import posixpath
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

import httpx
from loguru import logger
from pydantic import BaseModel, TypeAdapter, ValidationError

from ..skills import (
    ListedSkill,
    OriginLink,
    SkillRepo,
    SkillsFlakeError,
    flake_subdir,
    origin_link,
    parse_skills_lock,
    reads_local_disk,
    skill_source,
)
from .client import BuilderClient, BuilderSystemMismatchError
from .models import CatalogListing, CatalogSkill, FlakeRef
from .skill_builds import is_skill_icon
from .skill_updates import FetchCredentials
from .skills_head import object_id, read_blob, skills_flake_at_head

# Carapace's own skills, following its main branch: every instance discovers them, whatever catalogs.json says.
CARAPACE_CATALOG = "github:thiesgerken/carapace?dir=src/carapace/assets/skills"
CATALOGS_PATH = "skills/catalogs.json"
_CATALOG_REFS = TypeAdapter(list[FlakeRef])


class CatalogsRefusedError(Exception):
    """skills/catalogs.json cannot be read, or the change cannot be made as asked; the message says why."""


@dataclass(frozen=True, slots=True)
class CatalogsFile:
    # The Git id of skills/catalogs.json at HEAD; empty without one.
    blob: str
    refs: list[str]


async def catalogs_at_head(repo_dir: Path) -> CatalogsFile:
    """skills/catalogs.json at HEAD, a JSON array of flake references; no file is no catalogs of the user's own."""
    blob = await object_id(repo_dir, f"HEAD:{CATALOGS_PATH}")
    if not blob:
        return CatalogsFile(blob="", refs=[])
    try:
        refs = _CATALOG_REFS.validate_json(await read_blob(repo_dir, blob))
    except ValidationError as exc:
        raise CatalogsRefusedError(
            f"{CATALOGS_PATH} is not a JSON array of flake references ({exc.errors()[0]['msg']}); fix it in the repo."
        ) from exc
    return CatalogsFile(blob=blob, refs=refs)


def with_catalog(refs: list[str], ref: str) -> list[str]:
    if ref == CARAPACE_CATALOG or ref in refs:
        raise CatalogsRefusedError(f"{ref} is already a catalog.")
    if reads_local_disk(ref):
        raise CatalogsRefusedError(f"{ref} names a local path; a catalog is a remote flake reference.")
    return [*refs, ref]


def without_catalog(refs: list[str], ref: str) -> list[str]:
    if ref == CARAPACE_CATALOG:
        raise CatalogsRefusedError("Carapace's own catalog is built in and cannot be removed.")
    if ref not in refs:
        raise CatalogsRefusedError(f"{ref} is not in {CATALOGS_PATH}.")
    return [other for other in refs if other != ref]


def catalogs_text(refs: list[str]) -> str:
    return json.dumps(refs, indent=2) + "\n"


def with_dir(ref: str, directory: str) -> str:
    """The flake reference *ref* with its `?dir=` set to *directory*, everything else (branch, tag, host) as written."""
    base, _, query = ref.partition("?")
    params = [(key, value) for key, value in parse_qsl(query, keep_blank_values=True) if key != "dir"]
    return f"{base}?{urlencode([*params, ('dir', directory)], safe='/')}"


def install_ref(catalog_ref: str, catalog_dir: str, skill: ListedSkill) -> str:
    """What installs *skill* of the catalog *catalog_ref* (in *catalog_dir* of its repository).

    A skill of the catalog's own repository is the catalog's reference with the skill's directory, so it follows
    the catalog's branch or tag. A skill the catalog takes from elsewhere is the reference the catalog wrote for it.
    The catalog's overrides of a skill do not come along: they are Nix code in its flake.nix, not part of the skill.
    """
    if skill.directory is None:
        return skill.origin
    return with_dir(catalog_ref, posixpath.join(catalog_dir, str(skill.directory)))


type SourceKey = tuple[str, str]


def source_key(repo: SkillRepo | None, subdir: str | None) -> SourceKey | None:
    """What two references to the same skill share, whatever ref or rev they name: repository and directory."""
    if repo is None:
        return None
    directory = posixpath.normpath(subdir.strip("/")) if subdir else ""
    return repo.label.lower(), "" if directory == "." else directory


class CatalogEntry(BaseModel):
    name: str
    description: str | None
    icon: str | None
    # Why its package does not evaluate; the install preview decides whether that matters.
    error: str
    install_ref: str
    # The repository it comes from, when that is not the catalog's own.
    source: str | None
    # The attribute it is installed under, when skills/flake.nix lists the same repository and directory.
    installed_as: str | None


class CatalogView(BaseModel):
    ref: str
    # host/owner/repo once the catalog was read, its reference until then.
    label: str
    # Where a browser shows it, with its directory and a branch or tag it names, once read (see skills.OriginLink).
    link: OriginLink | None
    # Carapace's own catalog, which is not in catalogs.json and cannot be removed.
    builtin: bool
    checked_at: datetime | None
    # Why it could not be read: fetched, locked or parsed.
    error: str | None
    skills: list[CatalogEntry]


class CatalogsView(BaseModel):
    catalogs: list[CatalogView]
    refreshing: bool
    # What is wrong with skills/catalogs.json; the built-in catalog shows regardless.
    catalogs_error: str | None


@dataclass(frozen=True, slots=True)
class _Read:
    checked_at: datetime
    # With its skills; None when the catalog could not be read.
    listing: CatalogListing | None
    error: str | None = None


class SkillCatalogs:
    def __init__(self, builder: BuilderClient | None, fetch_credentials: FetchCredentials) -> None:
        self._builder = builder
        self._fetch_credentials = fetch_credentials
        self._read: dict[tuple[Path, str], _Read] = {}
        self._running: dict[Path, asyncio.Task[None]] = {}

    def refreshing(self, repo_dir: Path) -> bool:
        return repo_dir in self._running

    def start(self, repo_dir: Path) -> None:
        """Read every catalog of *repo_dir* again in the background, unless that already runs."""
        if repo_dir in self._running:
            return
        task = asyncio.create_task(self._refresh(repo_dir))
        task.add_done_callback(lambda done: _log_crash(done, repo_dir))
        self._running[repo_dir] = task

    async def wait(self, repo_dir: Path) -> None:
        if (task := self._running.get(repo_dir)) is not None:
            await asyncio.shield(task)

    async def refresh_every(self, interval: timedelta, repo_dirs: Callable[[], Iterable[Path]]) -> None:
        """Read every repo's catalogs now and then once per *interval*."""
        while True:
            for repo_dir in repo_dirs():
                self.start(repo_dir)
            await asyncio.sleep(interval.total_seconds())

    async def view(self, repo_dir: Path) -> CatalogsView:
        """Every catalog of *repo_dir* as last read, each skill marked when skills/flake.nix lists it already.

        Starts reading the catalogs none was read of yet, such as after a restart.
        """
        refs, catalogs_error = await _catalog_refs(repo_dir)
        if any((repo_dir, ref) not in self._read for ref in refs):
            self.start(repo_dir)
        head = await skills_flake_at_head(repo_dir)
        installed = {
            key: skill.name
            for skill in (head.skills if head is not None else [])
            if (key := source_key(skill.source, skill.subdir)) is not None
        }
        return CatalogsView(
            catalogs=[self._catalog_view(repo_dir, ref, installed) for ref in refs],
            refreshing=self.refreshing(repo_dir),
            catalogs_error=catalogs_error,
        )

    async def _refresh(self, repo_dir: Path) -> None:
        try:
            refs, _ = await _catalog_refs(repo_dir)
            # Until every catalog at HEAD has a read: one added while this ran found it running and started nothing.
            while refs:
                read = await asyncio.gather(*(self._read_catalog(repo_dir, ref) for ref in refs))
                self._read |= {(repo_dir, ref): result for ref, result in zip(refs, read, strict=True)}
                refs = [ref for ref in (await _catalog_refs(repo_dir))[0] if (repo_dir, ref) not in self._read]
        finally:
            del self._running[repo_dir]

    async def _read_catalog(self, repo_dir: Path, ref: str) -> _Read:
        now = datetime.now(UTC)
        if self._builder is None:
            return _Read(now, None, "No skill builder is configured (CARAPACE_BUILDER_URL).")
        previous = self._read.get((repo_dir, ref))
        known = previous.listing if previous is not None else None
        # A skill that failed may have failed for a moment (a fetch): the same version is evaluated again then.
        if known is not None and known.skills is not None and any(skill.error for skill in known.skills.values()):
            known = None
        try:
            result = await self._builder.catalog(
                ref, known.locked_url if known is not None else None, self._fetch_credentials(repo_dir)
            )
        except (httpx.HTTPError, BuilderSystemMismatchError) as exc:
            logger.warning(f"Cannot read the skill catalog {ref}: {type(exc).__name__}: {exc}")
            return _Read(now, None, f"The skill builder is unavailable: {exc}")
        if result.listing is None:
            return _Read(now, None, result.log_tail)
        if result.listing.skills is None:
            # The builder evaluated nothing: the catalog is still at the version the last read covered.
            assert known is not None and known.locked_url == result.listing.locked_url
            return _Read(now, known)
        return _Read(now, result.listing)

    def _catalog_view(self, repo_dir: Path, ref: str, installed: dict[SourceKey, str]) -> CatalogView:
        read = self._read.get((repo_dir, ref))
        builtin = ref == CARAPACE_CATALOG
        if read is None or read.listing is None:
            return CatalogView(
                ref=ref,
                label=ref,
                link=None,
                builtin=builtin,
                checked_at=read.checked_at if read is not None else None,
                error=read.error if read is not None else None,
                skills=[],
            )
        listing = read.listing
        repo = skill_source(listing.locked)
        catalog_dir = flake_subdir(listing.locked, {}) or ""
        try:
            listed = parse_skills_lock(listing.lock)
        except SkillsFlakeError as exc:
            return CatalogView(
                ref=ref, label=ref, link=None, builtin=builtin, checked_at=read.checked_at, error=str(exc), skills=[]
            )
        assert listing.skills is not None
        return CatalogView(
            ref=ref,
            label=repo.label if repo is not None else ref,
            link=origin_link(listing.locked, listing.original),
            builtin=builtin,
            checked_at=read.checked_at,
            error=None,
            skills=[_entry(ref, catalog_dir, repo, skill, listing.skills, installed) for skill in listed],
        )


def _entry(
    catalog_ref: str,
    catalog_dir: str,
    catalog_repo: SkillRepo | None,
    skill: ListedSkill,
    summaries: dict[str, CatalogSkill],
    installed: dict[SourceKey, str],
) -> CatalogEntry:
    summary = summaries.get(skill.name) or CatalogSkill(error="The builder said nothing about this skill.")
    if skill.directory is not None:
        key, source = source_key(catalog_repo, posixpath.join(catalog_dir, str(skill.directory))), None
    else:
        key = source_key(skill.source, skill.subdir)
        own = catalog_repo is not None and skill.source is not None and skill.source.label == catalog_repo.label
        source = skill.source.label if skill.source is not None and not own else None
    return CatalogEntry(
        name=skill.name,
        description=summary.description,
        icon=summary.icon if summary.icon is not None and is_skill_icon(summary.icon) else None,
        error=summary.error,
        install_ref=install_ref(catalog_ref, catalog_dir, skill),
        source=source,
        installed_as=installed.get(key) if key is not None else None,
    )


async def _catalog_refs(repo_dir: Path) -> tuple[list[str], str | None]:
    """The built-in catalog and catalogs.json's, or only the built-in one with what is wrong with the file."""
    try:
        return [CARAPACE_CATALOG, *(await catalogs_at_head(repo_dir)).refs], None
    except CatalogsRefusedError as exc:
        return [CARAPACE_CATALOG], str(exc)


def _log_crash(task: asyncio.Task[None], repo_dir: Path) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.opt(exception=exc).error(f"Reading the skill catalogs of {repo_dir} crashed")

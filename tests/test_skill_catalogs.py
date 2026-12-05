"""Skill catalogs: what the builder reads of one, how its skills are installed and matched, and catalogs.json."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any, cast

import pytest

from carapace.builder import nix
from carapace.builder.client import BuilderClient
from carapace.builder.models import CatalogListing, CatalogResult, CatalogSkill, FetchCredential
from carapace.builder.skill_catalogs import (
    CARAPACE_CATALOG,
    CatalogsRefusedError,
    SkillCatalogs,
    install_ref,
    with_catalog,
    with_dir,
    without_catalog,
)
from carapace.builder.skill_updates import no_fetch_credentials
from carapace.skills import ListedSkill, SkillRepo, parse_skills_lock
from tests.skills_flake import write_skills_flake

_NAR = {"narHash": "sha256-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="}
_SYSTEM = "x86_64-linux"


def _catalog_lock(local: dict[str, str], external: dict[str, dict[str, Any]]) -> str:
    """A skills flake's lock: *local* skills by directory, *external* ones by their original attributes."""
    nodes: dict[str, Any] = {
        "nixpkgs": {"locked": {"type": "github", "owner": "NixOS", "repo": "nixpkgs", "rev": "0" * 40, **_NAR}},
        "carapace": {"locked": {"type": "github", "owner": "thiesgerken", "repo": "carapace", "rev": "1" * 40, **_NAR}},
    }
    nodes |= {name: {"locked": {"type": "path", "path": f"./{directory}"}} for name, directory in local.items()}
    nodes |= {
        name: {"locked": {**original, "rev": "3" * 40, **_NAR}, "original": original}
        for name, original in external.items()
    }
    nodes["root"] = {"inputs": {name: name for name in nodes}}
    return json.dumps({"nodes": nodes, "root": "root", "version": 7})


# --- Install references ----------------------------------------------------------------------------------------------


def test_a_catalogs_own_skill_installs_from_the_catalogs_reference_with_its_directory() -> None:
    lock = _catalog_lock({"weather": "weather"}, {})
    [weather] = [skill for skill in parse_skills_lock(lock) if skill.name == "weather"]

    assert install_ref("github:alice/knowledge/dev?dir=skills", "skills", weather) == (
        "github:alice/knowledge/dev?dir=skills/weather"
    )
    assert install_ref("git+https://git.example.org/alice/knowledge?ref=dev&dir=skills", "skills", weather) == (
        "git+https://git.example.org/alice/knowledge?ref=dev&dir=skills/weather"
    )
    assert install_ref("github:alice/skills", "", weather) == "github:alice/skills?dir=weather"


def test_a_skill_the_catalog_takes_from_elsewhere_installs_from_the_reference_it_wrote() -> None:
    lock = _catalog_lock(
        {}, {"tracker": {"type": "github", "owner": "bob", "repo": "tools", "ref": "v2", "dir": "tracker"}}
    )
    [tracker] = parse_skills_lock(lock)

    assert install_ref("github:alice/knowledge?dir=skills", "skills", tracker) == "github:bob/tools/v2?dir=tracker"


def test_with_dir_replaces_only_the_directory() -> None:
    assert with_dir("github:a/b?host=git.example.org&dir=old", "new/x") == "github:a/b?host=git.example.org&dir=new/x"


# --- catalogs.json ---------------------------------------------------------------------------------------------------


def test_a_catalog_is_added_once_and_the_built_in_one_is_neither_added_nor_removed() -> None:
    refs = with_catalog([], "github:alice/knowledge?dir=skills")

    assert refs == ["github:alice/knowledge?dir=skills"]
    with pytest.raises(CatalogsRefusedError, match="already a catalog"):
        with_catalog(refs, "github:alice/knowledge?dir=skills")
    with pytest.raises(CatalogsRefusedError, match="already a catalog"):
        with_catalog(refs, CARAPACE_CATALOG)
    with pytest.raises(CatalogsRefusedError, match="local path"):
        with_catalog(refs, "path:/etc")
    with pytest.raises(CatalogsRefusedError, match="built in"):
        without_catalog(refs, CARAPACE_CATALOG)
    with pytest.raises(CatalogsRefusedError, match=r"not in skills/catalogs\.json"):
        without_catalog(refs, "github:bob/knowledge?dir=skills")
    assert without_catalog(refs, "github:alice/knowledge?dir=skills") == []


# --- The server's view -----------------------------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit_all(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "skills")


ALICE = "github:alice/knowledge/dev?dir=skills"


class FakeBuilder:
    def __init__(self, answers: dict[str, CatalogResult]) -> None:
        self.answers = answers
        self.asked: list[tuple[str, str | None]] = []

    async def catalog(self, ref: str, known: str | None, credential: FetchCredential | None) -> CatalogResult:
        self.asked.append((ref, known))
        answer = self.answers[ref]
        if answer.listing is not None and answer.listing.locked_url == known:
            return CatalogResult(listing=answer.listing.model_copy(update={"skills": None}))
        return answer


def _alice() -> CatalogResult:
    lock = _catalog_lock(
        {"weather": "weather"},
        {"tracker": {"type": "github", "owner": "someone", "repo": "tracker"}},
    )
    locked = {"type": "github", "owner": "alice", "repo": "knowledge", "ref": "dev", "dir": "skills", "rev": "4" * 40}
    skills = {
        "weather": CatalogSkill(description="Forecasts.", icon="🌦️"),
        "tracker": CatalogSkill(error="error: attribute 'mkSkill' missing"),
    }
    listing = CatalogListing(
        locked_url=f"github:alice/knowledge/{'4' * 40}?dir=skills",
        locked=locked,
        original=locked,
        lock=lock,
        skills=skills,
    )
    return CatalogResult(listing=listing)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Lists tracker from someone, weather from alice's repo at a pinned rev, and catalogs.json with alice's."""
    _git(tmp_path, "init", "-q")
    write_skills_flake(tmp_path / "skills", [], external=["tracker"])
    lock = json.loads((tmp_path / "skills" / "flake.lock").read_text())
    lock["nodes"]["mine"] = {
        "locked": {
            "type": "github",
            "owner": "Alice",
            "repo": "knowledge",
            "rev": "5" * 40,
            "dir": "skills/weather/",
            **_NAR,
        },
        "original": {
            "type": "github",
            "owner": "Alice",
            "repo": "knowledge",
            "rev": "5" * 40,
            "dir": "skills/weather/",
        },
    }
    lock["nodes"]["root"]["inputs"]["mine"] = "mine"
    (tmp_path / "skills" / "flake.lock").write_text(json.dumps(lock))
    (tmp_path / "skills" / "catalogs.json").write_text(json.dumps([ALICE]))
    _commit_all(tmp_path)
    return tmp_path


def _carapace_catalog() -> CatalogResult:
    return CatalogResult(log_tail="error: unable to download 'https://api.github.com/…': HTTP error 503")


async def _viewed(catalogs: SkillCatalogs, repo: Path) -> Any:
    await catalogs.view(repo)
    await catalogs.wait(repo)
    return await catalogs.view(repo)


async def test_the_view_lists_each_catalogs_skills_with_install_references_and_installed_markers(repo: Path) -> None:
    builder = FakeBuilder({CARAPACE_CATALOG: _carapace_catalog(), ALICE: _alice()})
    catalogs = SkillCatalogs(cast(BuilderClient, builder), no_fetch_credentials)

    view = await _viewed(catalogs, repo)

    builtin, alice = view.catalogs
    assert (builtin.ref, builtin.builtin, builtin.skills) == (CARAPACE_CATALOG, True, [])
    assert "HTTP error 503" in (builtin.error or "")
    assert (alice.label, alice.builtin, alice.error) == ("github.com/alice/knowledge", False, None)
    assert alice.link is not None and (alice.link.dir, alice.link.ref) == ("skills", "dev")
    entries = {entry.name: entry for entry in alice.skills}
    # Installed from the same repository and directory, at another rev and with another spelling.
    assert entries["weather"].model_dump() == {
        "name": "weather",
        "description": "Forecasts.",
        "icon": "🌦️",
        "error": "",
        "install_ref": "github:alice/knowledge/dev?dir=skills/weather",
        "source": None,
        "installed_as": "mine",
    }
    # A skill from elsewhere names where it comes from; one that does not evaluate keeps its row.
    assert entries["tracker"].source == "github.com/someone/tracker"
    assert entries["tracker"].installed_as == "tracker"
    assert entries["tracker"].error == "error: attribute 'mkSkill' missing"
    assert entries["tracker"].install_ref == "github:someone/tracker"


def _healthy_alice() -> CatalogResult:
    result = _alice()
    assert result.listing is not None and result.listing.skills is not None
    skills = {**result.listing.skills, "tracker": CatalogSkill(description="Track parcels.")}
    return CatalogResult(listing=result.listing.model_copy(update={"skills": skills}))


async def test_a_catalog_at_the_version_read_before_is_not_evaluated_again(repo: Path) -> None:
    builder = FakeBuilder({CARAPACE_CATALOG: _carapace_catalog(), ALICE: _healthy_alice()})
    catalogs = SkillCatalogs(cast(BuilderClient, builder), no_fetch_credentials)
    await _viewed(catalogs, repo)

    catalogs.start(repo)
    await catalogs.wait(repo)
    view = await catalogs.view(repo)

    assert builder.asked[-1] == (ALICE, f"github:alice/knowledge/{'4' * 40}?dir=skills")
    assert [entry.name for entry in view.catalogs[1].skills] == ["tracker", "weather"]
    assert view.catalogs[1].skills[0].description == "Track parcels."


async def test_a_catalog_with_a_failed_skill_is_evaluated_again_on_refresh(repo: Path) -> None:
    builder = FakeBuilder({CARAPACE_CATALOG: _carapace_catalog(), ALICE: _alice()})
    catalogs = SkillCatalogs(cast(BuilderClient, builder), no_fetch_credentials)
    await _viewed(catalogs, repo)
    builder.answers[ALICE] = _healthy_alice()

    catalogs.start(repo)
    await catalogs.wait(repo)
    view = await catalogs.view(repo)

    assert builder.asked[-1] == (ALICE, None)
    assert {entry.name: entry.error for entry in view.catalogs[1].skills} == {"tracker": "", "weather": ""}


async def test_a_catalog_added_while_a_refresh_runs_is_read_by_that_refresh(repo: Path) -> None:
    (repo / "skills" / "catalogs.json").write_text("[]\n")
    _commit_all(repo)
    bob = "github:bob/knowledge?dir=skills"
    builder = GatedBuilder({CARAPACE_CATALOG: _carapace_catalog(), bob: _carapace_catalog()})
    catalogs = SkillCatalogs(cast(BuilderClient, builder), no_fetch_credentials)
    catalogs.start(repo)
    await builder.reading.wait()

    # The commit of the add lands while the built-in catalog is being read; its start() finds a refresh running.
    (repo / "skills" / "catalogs.json").write_text(json.dumps([bob]))
    _commit_all(repo)
    catalogs.start(repo)
    builder.gate.set()
    await catalogs.wait(repo)

    view = await catalogs.view(repo)
    assert [ref for ref, _ in builder.asked] == [CARAPACE_CATALOG, bob]
    assert view.catalogs[1].checked_at is not None and not view.refreshing


class GatedBuilder(FakeBuilder):
    """Holds every read until *gate* is set, and says when the first one started."""

    def __init__(self, answers: dict[str, CatalogResult]) -> None:
        super().__init__(answers)
        self.reading, self.gate = asyncio.Event(), asyncio.Event()

    async def catalog(self, ref: str, known: str | None, credential: FetchCredential | None) -> CatalogResult:
        self.reading.set()
        await self.gate.wait()
        return await super().catalog(ref, known, credential)


async def test_a_broken_catalogs_json_leaves_the_built_in_catalog(repo: Path) -> None:
    (repo / "skills" / "catalogs.json").write_text('{"not": "a list"}\n')
    _commit_all(repo)
    catalogs = SkillCatalogs(
        cast(BuilderClient, FakeBuilder({CARAPACE_CATALOG: _carapace_catalog()})), no_fetch_credentials
    )

    view = await _viewed(catalogs, repo)

    assert [catalog.ref for catalog in view.catalogs] == [CARAPACE_CATALOG]
    assert "skills/catalogs.json is not a JSON array of flake references" in (view.catalogs_error or "")


async def test_without_a_builder_every_catalog_says_so(repo: Path) -> None:
    view = await _viewed(SkillCatalogs(None, no_fetch_credentials), repo)

    assert {catalog.error for catalog in view.catalogs} == {"No skill builder is configured (CARAPACE_BUILDER_URL)."}


# --- The builder's read ----------------------------------------------------------------------------------------------


class FakeNix:
    def __init__(
        self, metadata: dict[str, Any] | None, batch_fails: bool = False, metadata_error: str = "error: cannot fetch"
    ) -> None:
        self.metadata, self.batch_fails, self.metadata_error = metadata, batch_fails, metadata_error
        self.runs: list[tuple[tuple[str, ...], dict[str, str] | None]] = []

    async def run(
        self, *args: str, credential: FetchCredential | None = None, env: dict[str, str] | None = None
    ) -> tuple[int, str, str]:
        self.runs.append((args, env))
        if args[:3] == ("nix", "flake", "metadata"):
            return (0, json.dumps(self.metadata), "") if self.metadata else (1, "", self.metadata_error)
        assert args[:2] == ("nix", "eval")
        target = next(arg for arg in args if "#packages." in arg)
        if target.endswith(f"#packages.{_SYSTEM}"):
            if self.batch_fails:
                return 1, "", "error: cannot fetch input 'broken'"
            return 0, json.dumps({"weather": {"description": "Forecasts.", "icon": None}, "default": {}}), ""
        name = target.rsplit(".", 1)[1]
        if name == "broken":
            return 1, "", "error: cannot fetch input 'broken'"
        return 0, json.dumps({"description": f"The {name} skill.", "icon": None}), ""


def _metadata(lock: str) -> dict[str, Any]:
    locked = {"type": "github", "owner": "alice", "repo": "knowledge", "dir": "skills", "rev": "4" * 40}
    return {
        "url": f"github:alice/knowledge/{'4' * 40}?dir=skills",
        "locked": locked,
        "original": locked,
        "locks": json.loads(lock),
    }


async def test_a_catalog_is_resolved_in_a_store_of_its_own_and_its_skills_evaluated_at_the_locked_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeNix(_metadata(_catalog_lock({"weather": "weather"}, {})))
    monkeypatch.setattr(nix, "_run", fake.run)
    store = tmp_path / "store"

    result = await nix.read_catalog("github:alice/knowledge?dir=skills", _SYSTEM, store, None, None)

    assert result.listing is not None
    # Only the lock's skills: a `default` package is no skill.
    assert result.listing.skills == {"weather": CatalogSkill(description="Forecasts.")}
    (metadata, metadata_env), (evaluation, evaluation_env) = fake.runs
    assert metadata[-2:] == ("--store", str(store)) and metadata_env == {"XDG_CACHE_HOME": str(store / "cache")}
    assert f"github:alice/knowledge/{'4' * 40}?dir=skills#packages.{_SYSTEM}" in evaluation
    assert "--store" not in evaluation and evaluation_env is None


async def test_a_known_version_is_not_evaluated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeNix(_metadata(_catalog_lock({"weather": "weather"}, {})))
    monkeypatch.setattr(nix, "_run", fake.run)

    known = f"github:alice/knowledge/{'4' * 40}?dir=skills"
    result = await nix.read_catalog("github:alice/knowledge?dir=skills", _SYSTEM, tmp_path, known, None)

    assert result.listing is not None and result.listing.skills is None
    assert len(fake.runs) == 1


async def test_one_skill_that_cannot_be_fetched_does_not_hide_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = _catalog_lock({"weather": "weather"}, {"broken": {"type": "github", "owner": "x", "repo": "broken"}})
    monkeypatch.setattr(nix, "_run", FakeNix(_metadata(lock), batch_fails=True).run)

    result = await nix.read_catalog("github:alice/knowledge?dir=skills", _SYSTEM, tmp_path, None, None)

    assert result.listing is not None and result.listing.skills is not None
    assert result.listing.skills["weather"] == CatalogSkill(description="The weather skill.")
    assert "cannot fetch input 'broken'" in result.listing.skills["broken"].error


@pytest.mark.parametrize(
    ("ref", "metadata", "message"),
    [
        ("path:/nix/var/carapace-builder", None, "names a path on the builder's disk"),
        # An indirect reference resolved through the builder's registry to a path on its disk.
        (
            "flake:mine",
            {
                "url": "path:/nix/var/carapace-builder",
                "locked": {"type": "path", "path": "/nix/var/carapace-builder"},
                "original": {"type": "indirect", "id": "mine"},
                "locks": {"nodes": {"root": {"inputs": {}}}, "root": "root", "version": 7},
            },
            "reads the builder's disk",
        ),
        ("github:alice/nothing", None, "error: cannot fetch"),
        ("github:alice/unlocked", {"url": "github:alice/unlocked/x", "locked": {}}, "has no flake.lock"),
    ],
)
async def test_a_catalog_that_cannot_be_read_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ref: str, metadata: dict[str, Any] | None, message: str
) -> None:
    fake = FakeNix(metadata)
    monkeypatch.setattr(nix, "_run", fake.run)

    result = await nix.read_catalog(ref, _SYSTEM, tmp_path, None, None)

    assert result.listing is None and message in result.log_tail
    assert not any(args[:2] == ("nix", "eval") for args, _ in fake.runs)


async def test_a_repository_without_a_skills_flake_says_what_a_catalog_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = "error: path '«github:alice/skills/4444444»/flake.nix' does not exist"
    monkeypatch.setattr(nix, "_run", FakeNix(None, metadata_error=error).run)

    result = await nix.read_catalog("github:alice/skills", _SYSTEM, tmp_path, None, None)

    assert result.listing is None
    assert result.log_tail.startswith("github:alice/skills has no flake.nix. A catalog is a skills flake")
    assert error in result.log_tail


def test_listed_skills_carry_their_subdirectory() -> None:
    lock = _catalog_lock(
        {"notes": "notes"}, {"tracker": {"type": "github", "owner": "bob", "repo": "tools", "dir": "tracker"}}
    )

    by_name = {skill.name: skill for skill in parse_skills_lock(lock)}

    assert by_name["tracker"] == ListedSkill(
        name="tracker",
        directory=None,
        origin="github:bob/tools?dir=tracker",
        locked_rev="3" * 40,
        locked_at=None,
        origin_link=by_name["tracker"].origin_link,
        source=SkillRepo(label="github.com/bob/tools", url="https://github.com/bob/tools"),
        subdir="tracker",
    )
    assert (by_name["notes"].directory, by_name["notes"].subdir) == (PurePosixPath("notes"), None)

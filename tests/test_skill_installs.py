"""Installing and uninstalling a skill: the builder's dry run, the preview the server keeps, and its commit."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from carapace.builder import nix
from carapace.builder.client import BuilderClient, BuilderUnavailableError
from carapace.builder.models import (
    CommandPreview,
    CredentialSlotDeclaration,
    FetchCredential,
    InstallPreview,
    SettingDeclaration,
    SkillInstall,
    SkillPreview,
    SkillsFlakeEdit,
    SkillUninstall,
)
from carapace.builder.skill_installs import (
    DryRunFailedError,
    InstallRefusedError,
    SkillInstalls,
    SkillNotListedError,
)
from carapace.builder.skill_updates import no_fetch_credentials
from carapace.builder.store import SkillStore
from carapace.git.store import ConcurrentChangeError, GitStore
from tests.skills_flake import write_skills_flake
from tests.test_builder import AUTH, GRACE, _app, archive

_SYSTEM = "x86_64-linux"
_NAR = {"narHash": "sha256-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="}


# --- The builder's dry run -------------------------------------------------------------------------------------------


class FakeTools:
    """flake-edit and nix as the dry runs call them: flake-edit appends to flake.nix, `nix flake lock` adds or drops
    the edited input. *fail* names the first command (by its argv prefix) that fails."""

    def __init__(self, source: Path, *, fail: tuple[str, ...] = (), new_input: dict[str, object] | None = None) -> None:
        self.source, self.fail = source, fail
        self.new_input = new_input or {"type": "github", "owner": "alice", "repo": "weather", "rev": "9" * 40, **_NAR}
        self.runs: list[tuple[tuple[str, ...], dict[str, str] | None, FetchCredential | None]] = []
        self.evaluated: object = {
            "skillDir": None,
            "skill": {"description": "Weather", "settings": {}, "credentials": {}, "commands": {}},
        }

    async def run(
        self, *args: str, credential: FetchCredential | None = None, env: dict[str, str] | None = None
    ) -> tuple[int, str, str]:
        self.runs.append((args, env, credential))
        command = tuple(arg for arg in args if not arg.startswith("-") and "/" not in arg)
        if self.fail and command[: len(self.fail)] == self.fail:
            return 1, "", f"error: {' '.join(self.fail)} failed"
        if args[0] == "flake-edit":
            edit = args[args.index("--no-lock") + 1 :]
            with (self.source / "flake.nix").open("a") as flake:
                flake.write(f"# {' '.join(edit)}\n")
            return 0, f"{edit[0]} done\n", ""
        if args[:3] == ("nix", "flake", "lock"):
            lock = json.loads((self.source / "flake.lock").read_text())
            flake = (self.source / "flake.nix").read_text()
            if "# add -- weather" in flake:
                lock["nodes"]["weather"] = {"locked": self.new_input}
                lock["nodes"]["root"]["inputs"]["weather"] = "weather"
            if "# remove -- tracker" in flake:
                del lock["nodes"]["tracker"], lock["nodes"]["root"]["inputs"]["tracker"]
            (self.source / "flake.lock").write_text(json.dumps(lock))
            return 0, "", "locked\n"
        if args[:2] == ("nix", "eval"):
            return 0, json.dumps(self.evaluated), ""
        assert args[:2] == ("nix", "build")
        return 0, "", ""

    def commands(self) -> list[tuple[str, ...]]:
        return [args for args, _, _ in self.runs]


@pytest.fixture
def source(tmp_path: Path) -> Path:
    write_skills_flake(tmp_path / "skills", ["notes"], external=["tracker"])
    return tmp_path / "skills"


async def test_an_install_adds_the_input_with_both_follows_and_locks_it_in_a_store_of_its_own(
    source: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tools = FakeTools(source)
    monkeypatch.setattr(nix, "_run", tools.run)
    credential = FetchCredential(host="github.com", token="t0ken")
    store = tmp_path / "store"

    result = await nix.install_skill(source, "weather", "github:alice/weather", _SYSTEM, store, credential)

    assert result.preview is not None
    edits = [args[args.index("--no-lock") + 1 :] for args in tools.commands() if args[0] == "flake-edit"]
    # `--`: a reference starting with a dash must not read as an option.
    assert edits == [
        ("add", "--", "weather", "github:alice/weather"),
        ("add-follow", "weather.nixpkgs", "nixpkgs"),
        ("add-follow", "weather.carapace", "carapace"),
    ]
    lock_args, lock_env, lock_credential = next(run for run in tools.runs if run[0][:3] == ("nix", "flake", "lock"))
    assert lock_args[-2:] == ("--store", str(store))
    assert lock_env == {"XDG_CACHE_HOME": str(store / "cache")}
    assert lock_credential == credential
    assert result.preview.edit.flake == (source / "flake.nix").read_text()
    assert json.loads(result.preview.edit.lock)["nodes"]["weather"]["locked"]["owner"] == "alice"
    evaluated = next(args for args in tools.commands() if args[:2] == ("nix", "eval"))
    assert f"path:{source}#packages.{_SYSTEM}.weather" in evaluated
    assert result.preview.skill.description == "Weather"


async def test_an_install_reads_skill_md_from_the_skill_directory_it_builds(
    source: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tools = FakeTools(source)
    skill_dir = f"/nix/store/{'a' * 32}-skill-weather-dir"
    tools.evaluated = {
        "skillDir": skill_dir,
        "skill": {"description": "Weather", "settings": {}, "credentials": {}, "commands": {}},
    }
    monkeypatch.setattr(nix, "_run", tools.run)
    read: list[str] = []

    def fake_docs(metadata: dict[str, str]) -> nix._SkillDocs:
        read.append(metadata["skillDir"])
        return nix._SkillDocs(skill_md="# Weather\n")

    monkeypatch.setattr(nix, "_skill_docs", fake_docs)

    result = await nix.install_skill(source, "weather", "github:alice/weather", _SYSTEM, tmp_path / "store", None)

    assert result.preview is not None and result.preview.skill_md == "# Weather\n"
    assert read == [skill_dir]
    assert f"path:{source}#packages.{_SYSTEM}.weather.skillDir" in tools.commands()[-1]


@pytest.mark.parametrize("fail", [("flake-edit", "add"), ("nix", "flake", "lock"), ("nix", "eval")])
async def test_a_failed_install_step_returns_the_log_and_no_preview(
    source: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fail: tuple[str, ...]
) -> None:
    monkeypatch.setattr(nix, "_run", FakeTools(source, fail=fail).run)

    result = await nix.install_skill(source, "weather", "github:alice/weather", _SYSTEM, tmp_path / "store", None)

    assert result.preview is None
    assert f"error: {' '.join(fail)} failed" in result.log_tail


async def test_an_install_of_a_path_on_the_builders_disk_is_refused_before_anything_evaluates_it(
    source: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tools = FakeTools(source, new_input={"type": "path", "path": "/nix/var/carapace-builder"})
    monkeypatch.setattr(nix, "_run", tools.run)

    result = await nix.install_skill(source, "weather", "path:/nix/var/carapace-builder", _SYSTEM, tmp_path, None)

    assert result.preview is None
    assert "reads the builder's disk" in result.log_tail
    assert not any(args[:2] == ("nix", "eval") for args in tools.commands())


async def test_an_uninstall_removes_the_input_and_checks_that_the_flake_still_evaluates(
    source: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tools = FakeTools(source)
    monkeypatch.setattr(nix, "_run", tools.run)

    result = await nix.uninstall_skill(source, "tracker", _SYSTEM, tmp_path / "store", None)

    assert result.edit is not None
    assert "tracker" not in json.loads(result.edit.lock)["nodes"]
    evaluated = tools.commands()[-1]
    assert evaluated[:2] == ("nix", "eval") and f"path:{source}#manifests.{_SYSTEM}" in evaluated


async def test_an_uninstall_that_leaves_an_override_behind_fails_with_nixs_word(
    source: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(nix, "_run", FakeTools(source, fail=("nix", "eval")).run)

    result = await nix.uninstall_skill(source, "tracker", _SYSTEM, tmp_path / "store", None)

    assert result.edit is None
    assert "error: nix eval failed" in result.log_tail


def test_the_install_route_takes_a_flake_reference_and_a_flake_attribute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, str, set[str]]] = []

    async def fake_install(
        source: Path, name: str, ref: str, system: str, store: Path, credential: FetchCredential | None
    ) -> SkillInstall:
        asked.append((name, ref, {path.name for path in source.iterdir()}))
        assert store.parent == source.parent
        return SkillInstall(log_tail="error: nope")

    monkeypatch.setattr(nix, "install_skill", fake_install)
    api = TestClient(_app(SkillStore(tmp_path, GRACE)))
    body = {"archive": archive({"flake.nix": b"{}", "flake.lock": b"{}"})}

    assert api.post("/install?skill=weather&ref=github:a/b", files=body).status_code in (401, 403)
    assert api.post("/install?skill=weather&ref=--help", headers=AUTH, files=body).status_code == 422
    assert api.post("/install?skill=a.b&ref=github:a/b", headers=AUTH, files=body).status_code == 422
    response = api.post("/install?skill=weather&ref=github:a/b", headers=AUTH, files=body)

    assert response.json() == {"preview": None, "log_tail": "error: nope"}
    assert asked == [("weather", "github:a/b", {"flake.nix", "flake.lock"})]


# --- The server's preview and commit ---------------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit_all(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    # The commit's author is the user; git still wants a committer, which CI's sandbox has none of.
    _git(tmp_path, "config", "user.name", "carapace")
    _git(tmp_path, "config", "user.email", "carapace@example.com")
    (tmp_path / "skills" / "notes").mkdir(parents=True)
    (tmp_path / "skills" / "notes" / "flake.nix").write_text("{ outputs = _: { }; }\n")
    write_skills_flake(tmp_path / "skills", ["notes"], external=["tracker"])
    _commit_all(tmp_path, "skills")
    return tmp_path


def with_input(repo: Path, name: str) -> SkillsFlakeEdit:
    lock = json.loads((repo / "skills" / "flake.lock").read_text())
    lock["nodes"][name] = {"locked": {"type": "github", "owner": "alice", "repo": name, "rev": "9" * 40, **_NAR}}
    lock["nodes"]["root"]["inputs"][name] = name
    return SkillsFlakeEdit(flake=f"# with {name}\n", lock=json.dumps(lock))


def without_input(repo: Path, name: str) -> SkillsFlakeEdit:
    lock = json.loads((repo / "skills" / "flake.lock").read_text())
    del lock["nodes"][name], lock["nodes"]["root"]["inputs"][name]
    return SkillsFlakeEdit(flake=f"# without {name}\n", lock=json.dumps(lock))


def preview_skill(settings: dict[str, SettingDeclaration] | None = None, icon: str | None = "🌦️") -> SkillPreview:
    return SkillPreview(
        description="Weather",
        icon=icon,
        settings=settings or {},
        credentials={"TOKEN": CredentialSlotDeclaration(type="secret")},
        commands={"weather": CommandPreview(description="Forecast")},
    )


class FakeBuilder:
    def __init__(self, install: SkillInstall | None = None, uninstall: SkillUninstall | None = None) -> None:
        self.answer_install, self.answer_uninstall = install, uninstall
        self.asked: list[tuple[str, ...]] = []

    async def install(self, archive: bytes, skill: str, ref: str, credential: FetchCredential | None) -> SkillInstall:
        self.asked.append(("install", skill, ref))
        assert self.answer_install is not None
        return self.answer_install

    async def uninstall(self, archive: bytes, skill: str, credential: FetchCredential | None) -> SkillUninstall:
        self.asked.append(("uninstall", skill))
        assert self.answer_uninstall is not None
        return self.answer_uninstall


def _installs(builder: FakeBuilder | None) -> SkillInstalls:
    return SkillInstalls(cast(BuilderClient, builder), no_fetch_credentials)


async def _commit(repo: Path, installs: SkillInstalls, preview_id: str) -> None:
    change = installs.take(repo, preview_id)
    await GitStore(repo).commit_replacing(
        change.files, unchanged={"skills": change.base_tree}, message=change.message, author="Demo <demo@example.com>"
    )


async def test_an_installed_skill_is_one_commit_of_flake_and_lock_as_the_user(repo: Path) -> None:
    edit = with_input(repo, "weather")
    installs = _installs(
        FakeBuilder(SkillInstall(preview=InstallPreview(edit=edit, skill=preview_skill(), skill_md="# W")))
    )

    preview = await installs.preview_install(repo, "weather", "github:alice/weather")
    await _commit(repo, installs, preview.id)

    assert (preview.skill.icon, preview.skill_md, preview.missing_settings) == ("🌦️", "# W", [])
    assert _git(repo, "show", "HEAD:skills/flake.nix") == "# with weather"
    assert json.loads(_git(repo, "show", "HEAD:skills/flake.lock")) == json.loads(edit.lock)
    # No required setting without a default: config.json stays as it was (here: absent).
    assert _git(repo, "log", "-1", "--format=%an|%s", "--name-only") == (
        "Demo|✨ skills: install weather\n\nskills/flake.lock\nskills/flake.nix"
    )
    assert _git(repo, "status", "--porcelain") == ""


async def test_a_skill_with_a_required_setting_without_default_is_installed_off(repo: Path) -> None:
    (repo / "skills" / "config.json").write_text('{"notes": {"settings": {"DAYS": 3}}}\n')
    _commit_all(repo, "config")
    settings = {
        "CITY": SettingDeclaration(type="str"),
        "UNITS": SettingDeclaration(type="str", default="metric"),
    }
    previewed = InstallPreview(edit=with_input(repo, "weather"), skill=preview_skill(settings), skill_md=None)
    installs = _installs(FakeBuilder(SkillInstall(preview=previewed)))

    preview = await installs.preview_install(repo, "weather", "github:alice/weather")
    await _commit(repo, installs, preview.id)

    assert preview.missing_settings == ["CITY"]
    assert json.loads(_git(repo, "show", "HEAD:skills/config.json")) == {
        "notes": {"settings": {"DAYS": 3}},
        "weather": {"enable": False},
    }


@pytest.mark.parametrize("name", ["tracker", "notes", "nixpkgs", "carapace"])
async def test_an_install_under_a_name_the_flake_already_has_is_refused(repo: Path, name: str) -> None:
    builder = FakeBuilder()

    with pytest.raises(InstallRefusedError, match=f"already has an input {name}"):
        await _installs(builder).preview_install(repo, name, "github:alice/weather")

    assert builder.asked == []


async def test_a_failed_dry_run_raises_the_builders_log(repo: Path) -> None:
    installs = _installs(FakeBuilder(SkillInstall(log_tail="error: cannot fetch github:alice/weather")))

    with pytest.raises(DryRunFailedError, match="cannot fetch"):
        await installs.preview_install(repo, "weather", "github:alice/weather")


async def test_without_a_builder_nothing_can_be_installed(repo: Path) -> None:
    with pytest.raises(BuilderUnavailableError, match="No skill builder"):
        await _installs(None).preview_install(repo, "weather", "github:alice/weather")


async def test_an_icon_the_ui_cannot_show_is_dropped(repo: Path) -> None:
    preview = InstallPreview(edit=with_input(repo, "weather"), skill=preview_skill(icon="two words"), skill_md=None)

    result = await _installs(FakeBuilder(SkillInstall(preview=preview))).preview_install(repo, "weather", "github:a/w")

    assert result.skill.icon is None


async def test_an_uninstall_removes_the_input_its_config_entry_and_its_override_directory(repo: Path) -> None:
    (repo / "skills" / "config.json").write_text('{"notes": {}, "tracker": {"settings": {"CITY": "Hamburg"}}}\n')
    (repo / "skills" / "tracker").mkdir()
    (repo / "skills" / "tracker" / "household.md").write_text("Household\n")
    _commit_all(repo, "override")
    installs = _installs(FakeBuilder(uninstall=SkillUninstall(edit=without_input(repo, "tracker"))))

    preview = await installs.preview_uninstall(repo, "tracker", overridden=False)
    await _commit(repo, installs, preview.id)

    assert (preview.config_entry, preview.directory) == (True, "skills/tracker")
    assert json.loads(_git(repo, "show", "HEAD:skills/config.json")) == {"notes": {}}
    assert "tracker" not in json.loads(_git(repo, "show", "HEAD:skills/flake.lock"))["nodes"]
    assert not (repo / "skills" / "tracker").exists()
    assert _git(repo, "log", "-1", "--format=%s") == "🔥 skills: uninstall tracker"
    assert _git(repo, "status", "--porcelain") == ""


async def test_an_uninstall_leaves_a_local_skills_directory_of_that_name_alone(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "skills" / "tracker" / "notes").mkdir(parents=True)
    write_skills_flake(tmp_path / "skills", {"notes": "tracker/notes"}, external=["tracker"])
    _commit_all(tmp_path, "skills")
    installs = _installs(FakeBuilder(uninstall=SkillUninstall(edit=without_input(tmp_path, "tracker"))))

    preview = await installs.preview_uninstall(tmp_path, "tracker", overridden=False)

    assert (preview.config_entry, preview.directory) == (False, None)


async def test_a_local_skill_cannot_be_uninstalled(repo: Path) -> None:
    builder = FakeBuilder()

    with pytest.raises(InstallRefusedError, match="local skill"):
        await _installs(builder).preview_uninstall(repo, "notes", overridden=False)
    with pytest.raises(SkillNotListedError):
        await _installs(builder).preview_uninstall(repo, "nobody", overridden=False)

    assert builder.asked == []


async def test_a_preview_commits_once_and_a_newer_one_replaces_it(repo: Path) -> None:
    preview = InstallPreview(edit=with_input(repo, "weather"), skill=preview_skill(), skill_md=None)
    installs = _installs(FakeBuilder(SkillInstall(preview=preview)))
    first = await installs.preview_install(repo, "weather", "github:alice/weather")
    second = await installs.preview_install(repo, "weather", "github:alice/weather")

    with pytest.raises(InstallRefusedError, match="preview is gone"):
        installs.take(repo, first.id)
    installs.take(repo, second.id)
    with pytest.raises(InstallRefusedError, match="preview is gone"):
        installs.take(repo, second.id)


async def test_a_preview_is_not_committed_once_skills_changed(repo: Path) -> None:
    preview = InstallPreview(edit=with_input(repo, "weather"), skill=preview_skill(), skill_md=None)
    installs = _installs(FakeBuilder(SkillInstall(preview=preview)))
    result = await installs.preview_install(repo, "weather", "github:alice/weather")
    (repo / "skills" / "notes" / "SKILL.md").write_text("# Notes\n")
    _commit_all(repo, "a push in between")

    with pytest.raises(ConcurrentChangeError, match="skills changed"):
        await _commit(repo, installs, result.id)

    assert _git(repo, "log", "-1", "--format=%s") == "a push in between"
    assert _git(repo, "status", "--porcelain") == ""


async def test_a_refused_uninstall_puts_the_removed_directory_back(repo: Path) -> None:
    (repo / "skills" / "tracker").mkdir()
    (repo / "skills" / "tracker" / "household.md").write_text("Household\n")
    _commit_all(repo, "override")
    installs = _installs(FakeBuilder(uninstall=SkillUninstall(edit=without_input(repo, "tracker"))))
    preview = await installs.preview_uninstall(repo, "tracker", overridden=False)
    (repo / "skills" / "notes" / "SKILL.md").write_text("# Notes\n")
    _commit_all(repo, "a push in between")

    with pytest.raises(ConcurrentChangeError):
        await _commit(repo, installs, preview.id)

    assert (repo / "skills" / "tracker" / "household.md").read_text() == "Household\n"
    assert _git(repo, "status", "--porcelain") == ""


async def test_an_overridden_skill_is_refused_with_what_to_do_first(repo: Path) -> None:
    builder = FakeBuilder()

    with pytest.raises(InstallRefusedError, match=r"remove overrides\.tracker there first"):
        await _installs(builder).preview_uninstall(repo, "tracker", overridden=True)

    assert builder.asked == []

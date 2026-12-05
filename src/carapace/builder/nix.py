"""The Nix commands the builder runs, each as a throwaway subprocess talking to the daemon.

Evaluation happens in these client processes, which run as the unprivileged API user: they
never see the cache signing key, and the daemon does not trust them, so a flake cannot turn
settings like the build sandbox off.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger
from pydantic import ValidationError

from ..skills import SkillsFlakeError, parse_skills_lock, reads_local_disk, refuse_builder_local
from .models import (
    BuildResult,
    CatalogListing,
    CatalogResult,
    CatalogSkill,
    FetchCredential,
    InputUpdate,
    InstallPreview,
    SkillDeclarations,
    SkillInstall,
    SkillPreview,
    SkillsFlakeEdit,
    SkillUninstall,
)
from .skill_dir import SkillFileError, checked_skill_dir, list_files, read_file

LOG_TAIL_CHARS = 16_000

# Inside the build sandbox /bin/sh is Nix's sandbox shell and the store database is not mounted.
# Without the sandbox the builder would run the image's /bin/sh, see /nix/var and fail.
_SANDBOX_PROBE = """
{ system, nonce }:
derivation {
  name = "carapace-builder-sandbox-probe";
  inherit system nonce;
  builder = "/bin/sh";
  args = [ "-c" "test ! -e /nix/var/nix/db && echo > $out" ];
}
"""

# The skill directory of an input's `locked` attributes (JSON) in the lock before and after an update, both as
# store paths. Copied under one fixed name, a directory's store path is a hash of its contents alone, so equal
# paths mean the update leaves the directory as it is, whatever else moved in the repository.
# `dir` (`?dir=` of the flake reference) is a flake attribute, not a fetcher's: fetchTree refuses it.
# `nix eval` calls a function with its `--argstr`s only on the way along an attribute path, hence `skillDirs`.
_SKILL_DIRS = """
{ before, after }:
let
  skillDir = attrs:
    let
      locked = builtins.fromJSON attrs;
      tree = builtins.fetchTree (removeAttrs locked [ "dir" ]);
    in
    builtins.path {
      name = "skill";
      path = if locked ? dir then "${tree}/${locked.dir}" else tree.outPath;
    };
in
{
  skillDirs = [ (skillDir before) (skillDir after) ];
}
"""


def _basic_auth(credential: FetchCredential) -> str:
    # The username the server's knowledge remote uses too; GitHub and Gitea ignore it next to a token.
    return base64.b64encode(f"x-access-token:{credential.token}".encode()).decode()


def _fetch_env(credential: FetchCredential) -> dict[str, str]:
    """The environment that lets one nix invocation's fetchers authenticate to *credential*'s host, and no other.

    Nix fetches `git+https` inputs with the git CLI, which ignores Nix's `access-tokens` and `netrc-file`, so a
    header scoped to the host reaches git through its environment config. `github:` inputs go through GitHub's API,
    which takes `access-tokens` only. Other hosts get no `access-tokens`: Nix's GitLab fetcher would print a token
    without a "PAT:" prefix in a warning.
    """
    remote = f"http.https://{credential.host}/"
    env = {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": f"{remote}.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {_basic_auth(credential)}",
        # Git sends the header on every request it makes itself, also to the base URL a redirect moved it to.
        "GIT_CONFIG_KEY_1": f"{remote}.followRedirects",
        "GIT_CONFIG_VALUE_1": "false",
    }
    if credential.host == "github.com":
        env["NIX_CONFIG"] = "\n".join(
            filter(None, [os.environ.get("NIX_CONFIG"), f"access-tokens = github.com={credential.token}"])
        )
    return env


def _redacted(log: str, credential: FetchCredential | None) -> str:
    if credential is None:
        return log
    return log.replace(credential.token, "<redacted>").replace(_basic_auth(credential), "<redacted>")


async def _run(
    *args: str, credential: FetchCredential | None = None, env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    """Run a command with *env* added; with *credential*, its fetchers may use it and its stderr never shows it."""
    added = {**(env or {}), **(_fetch_env(credential) if credential else {})}
    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, **added} if added else None,
    )
    try:
        stdout, stderr = await process.communicate()
    except asyncio.CancelledError:
        # A build that timed out: asyncio leaves the process running, and the daemon builds on for it.
        process.kill()
        await process.wait()
        raise
    assert process.returncode is not None
    return process.returncode, stdout.decode(errors="replace"), _redacted(stderr.decode(errors="replace"), credential)


def _tail(log: str) -> str:
    return log[-LOG_TAIL_CHARS:]


async def current_system() -> str:
    code, stdout, stderr = await _run("nix", "config", "show", "system")
    if code != 0:
        raise RuntimeError(f"Cannot read the Nix system: {_tail(stderr)}")
    return stdout.strip()


async def verify_sandbox(system: str) -> None:
    """Build a fresh probe derivation; fails unless the daemon enforces the build sandbox."""
    code, _, stderr = await _run(
        "nix",
        "build",
        "--no-link",
        "--expr",
        _SANDBOX_PROBE,
        "--argstr",
        "system",
        system,
        # A new derivation every start, so the probe really builds instead of hitting the store.
        "--argstr",
        "nonce",
        str(time.time_ns()),
    )
    if code != 0:
        raise RuntimeError(
            "The Nix build sandbox is not effective; see docs/builder.md for what the host must allow "
            f"(user namespaces, e.g. kernel.apparmor_restrict_unprivileged_userns on Ubuntu):\n{_tail(stderr)}"
        )


async def collect_garbage() -> str:
    """Delete every store path no GC root keeps alive; the daemon allows this for untrusted users."""
    code, stdout, stderr = await _run("nix-store", "--gc")
    if code != 0:
        raise RuntimeError(f"nix-store --gc failed: {_tail(stderr)}")
    return _tail(stdout + stderr)


@dataclass(frozen=True, slots=True)
class _SkillDocs:
    skill_dir: str | None = None
    skill_md: str | None = None
    skill_files: list[str] = field(default_factory=list)


_NO_DOCS = _SkillDocs()


# Nix's message for a file a skill's flake reads that is not in what it got, e.g. an override's text kept
# outside skills/<attr>/. It names the builder's copy, while the same build works in the user's checkout.
# Path coercion (`"${./x}"`, an `extraFiles` value) and `builtins.readFile` word it differently.
_MISSING_SOURCE_PATH = re.compile(
    r"(?:path|opening file) '/nix/store/[0-9a-df-np-sv-z]{32}-source/[^']*'"
    r"(?: does not exist|: No such file or directory)"
)
_ARCHIVE_HINT = (
    "\nIf that path is in your skills/ directory: the builder gets only skills/flake.nix, flake.lock, config.json, "
    "the skill's own directory and skills/<attribute>/. Keep an override's files in skills/<attribute>/ "
    "(docs/sharing-skills.md)."
)


def _failure_log(log: str) -> str:
    """The end of *log*, with the archive hint when Nix missed a path of a source it got."""
    return _tail(log) + (_ARCHIVE_HINT if _MISSING_SOURCE_PATH.search(log) else "")


def _failed(
    key: str,
    skill: str,
    log: str,
    docs: _SkillDocs = _NO_DOCS,
    declarations: SkillDeclarations | None = None,
    metadata: object = None,
) -> BuildResult:
    return BuildResult(
        key=key,
        skill=skill,
        state="failed",
        metadata=metadata,
        log_tail=_failure_log(log),
        skill_dir=docs.skill_dir,
        skill_md=docs.skill_md,
        skill_files=docs.skill_files,
        declarations=declarations,
    )


async def _declarations(
    source: Path, system: str, skill: str, credential: FetchCredential | None
) -> SkillDeclarations | None:
    """What the package declares, which needs no values: what the Knowledge view offers to configure.

    None when it does not evaluate, in which case the manifest's evaluation fails too and its log says why,
    or when it is not what `SkillDeclarations` describes.
    """
    code, stdout, _ = await _run(
        "nix",
        "eval",
        "--json",
        "--no-update-lock-file",
        f"path:{source}#packages.{system}.{skill}.passthru.carapace",
        "--apply",
        "c: { inherit (c) settings credentials; }",
        credential=credential,
    )
    if code != 0:
        return None
    try:
        return SkillDeclarations.model_validate_json(stdout)
    except ValidationError as exc:
        # Helpers newer than this builder (another setting type, say): the form waits, the build goes on.
        logger.warning(f"Skill {skill} declares what this builder cannot read: {exc}")
        return None


def _skill_docs(metadata: object) -> _SkillDocs:
    """The skill directory the metadata names, its SKILL.md and its file list."""
    skill_dir = checked_skill_dir(metadata)
    if skill_dir is None:
        return _SkillDocs()
    try:
        skill_md: str | None = read_file(skill_dir, "SKILL.md").decode()
    except FileNotFoundError:
        skill_md = None
    return _SkillDocs(skill_dir=skill_dir, skill_md=skill_md, skill_files=list_files(skill_dir))


_NO_MANIFESTS = (
    "skills/flake.nix has no manifests for its skills: write its outputs with carapace.lib.skillsFlake "
    '(docs/skill-flakes.md, "The skills flake").\n'
)


async def build_skill(
    source: Path, key: str, skill: str, system: str, roots: Path, credential: FetchCredential | None
) -> BuildResult:
    """Build `packages.<system>.<skill>` of the skills flake in `source` and read its manifest.

    *credential* is what fetching its inputs may use (`_fetch_env`).

    Only that attribute is evaluated, so a broken skill does not stop the others' builds. A skill that
    skills/config.json turns off is not built: its manifest says so and nothing else.
    """
    if not (source / "flake.lock").is_file():
        return _failed(key, skill, "skills/flake.lock is missing. The builder never writes lock files; commit one.")
    declarations = await _declarations(source, system, skill, credential)
    # The manifest first: it fails fast on a mistake in the declarations or settings, before any build runs.
    code, stdout, eval_log = await _run(
        "nix",
        "eval",
        "--json",
        "--no-update-lock-file",
        f"path:{source}#manifests.{system}.{skill}",
        credential=credential,
    )
    if code != 0:
        missing = "does not provide attribute 'manifests" in eval_log
        return _failed(key, skill, (_NO_MANIFESTS if missing else "") + eval_log, declarations=declarations)
    metadata = json.loads(stdout)
    if isinstance(metadata, dict) and metadata.get("enable") is False:
        return BuildResult(key=key, skill=skill, state="succeeded", metadata=metadata, declarations=declarations)
    package = f"path:{source}#packages.{system}.{skill}"
    # The skill directory alone, which only copies files: its SKILL.md is readable before the commands build.
    # A manifest that names none leaves the docs empty, and the server reports that.
    if isinstance(metadata, dict) and "skillDir" in metadata:
        code, _, dir_log = await _run(
            "nix",
            "build",
            "--no-update-lock-file",
            "--no-link",
            f"{package}.skillDir",
            credential=credential,
        )
        if code != 0:
            return _failed(key, skill, dir_log, declarations=declarations, metadata=metadata)
    try:
        docs = _skill_docs(metadata)
    except (SkillFileError, OSError, UnicodeDecodeError) as exc:
        return _failed(
            key, skill, f"Cannot read the skill directory: {exc}", declarations=declarations, metadata=metadata
        )
    code, stdout, build_log = await _run(
        "nix",
        "build",
        "--no-update-lock-file",
        "--print-build-logs",
        "--json",
        # A GC root per key, under the builder's state, keeps the outputs until GC drops it.
        "--out-link",
        str(roots / key),
        package,
        credential=credential,
    )
    if code != 0:
        return _failed(key, skill, build_log, docs, declarations, metadata)
    store_paths = [path for built in json.loads(stdout) for path in built["outputs"].values()]
    return BuildResult(
        key=key,
        skill=skill,
        state="succeeded",
        store_paths=store_paths,
        metadata=metadata,
        log_tail=_tail(build_log),
        skill_dir=docs.skill_dir,
        skill_md=docs.skill_md,
        skill_files=docs.skill_files,
        declarations=declarations,
    )


async def update_input(
    source: Path, name: str, out: Path, store: Path, credential: FetchCredential | None
) -> InputUpdate:
    """The lock of the skills flake in *source* after `nix flake update <name>`, written to *out*, not *source*.

    Only that input moves, so nixpkgs and carapace stay as locked, and one input that cannot be fetched
    does not hide the others' updates. An input pinned to a rev or tag never moves.

    Fetches go to the throwaway *store*, not the daemon's: an update locks whatever a local skill's
    flake.nix names, unlocked `path:/…` inputs included, and the shared store is what the binary cache
    serves. Builds never fetch those, since they refuse to change the lock.

    Nix's fetcher cache goes there too. When a fetch fails, Nix falls back to the Git clone it cached
    and locks its newest commit, so with a shared cache a user without access to a private repository
    would get the head another user's token fetched, knowing nothing but its URL.

    For an input from elsewhere that moved, the skill directories before and after are compared in the
    same store (`_SKILL_DIRS`): a repository's new commit need not touch the skill.
    """
    code, _, log = await _run_in(
        store,
        "nix",
        "flake",
        "update",
        name,
        "--flake",
        f"path:{source}",
        "--output-lock-file",
        str(out),
        credential=credential,
    )
    if code != 0:
        return InputUpdate(log_tail=_tail(log))
    lock = out.read_text()
    before, after = _locked((source / "flake.lock").read_text(), name), _locked(lock, name)
    if after["type"] == "path":
        return InputUpdate(lock=lock, log_tail=_tail(log))
    if before == after:
        return InputUpdate(lock=lock, log_tail=_tail(log), skill_dir_changed=False)
    if before["type"] == "path":
        # A local skill whose input now names a flake elsewhere: no locked directory to compare with.
        return InputUpdate(lock=lock, log_tail=_tail(log), skill_dir_changed=True)
    code, stdout, eval_log = await _run_in(
        store,
        "nix",
        "eval",
        "--json",
        "--expr",
        _SKILL_DIRS,
        "skillDirs",
        "--argstr",
        "before",
        json.dumps(before),
        "--argstr",
        "after",
        json.dumps(after),
        credential=credential,
    )
    if code != 0:
        return InputUpdate(log_tail=_tail(f"{log}\n{eval_log}"))
    dir_before, dir_after = json.loads(stdout)
    return InputUpdate(lock=lock, log_tail=_tail(log), skill_dir_changed=dir_before != dir_after)


async def _run_in(store: Path, *args: str, credential: FetchCredential | None) -> tuple[int, str, str]:
    """Run a nix command with *store* as its store and fetcher cache (`update_input` says why)."""
    return await _run(*args, "--store", str(store), credential=credential, env={"XDG_CACHE_HOME": str(store / "cache")})


def _locked(lock_text: str, name: str) -> dict[str, object]:
    """The `locked` attributes of the skills flake's input *name* in a flake.lock."""
    lock = json.loads(lock_text)
    nodes = lock["nodes"]
    return nodes[nodes[lock["root"]]["inputs"][name]]["locked"]


# What a skill to install declares and what each of its commands needs, for the settings' defaults. A setting without
# a default throws when a command's needs read it; those commands name such settings instead of needs. `tryEval` only
# in that case, so any other mistake fails the evaluation with Nix's message.
_INSTALL_PREVIEW = """
package:
let
  c = package.passthru.carapace;
  missing = builtins.filter (setting: !(c.settings.${setting} ? default)) (builtins.attrNames c.settings);
  values = builtins.mapAttrs (setting: declared: declared.default or (throw "no default for ${setting}")) c.settings;
  needs = package.passthru.carapaceNeeds values;
  resolved =
    cmd:
    if missing == [ ] then
      { needs = needs.${cmd}; }
    else
      let
        tried = builtins.tryEval (builtins.deepSeq needs.${cmd} needs.${cmd});
      in
      if tried.success then { needs = tried.value; } else { depends_on = missing; };
in
{
  skillDir = c.skillDir or null;
  skill = {
    inherit (c) description settings credentials;
    icon = c.icon or null;
    commands = builtins.mapAttrs (cmd: command: command // resolved cmd) c.commands;
  };
}
"""


async def _flake_edit(source: Path, *args: str) -> tuple[int, str]:
    """flake-edit on the skills flake in *source*: it only edits flake.nix, `_edit_and_lock` locks."""
    code, stdout, stderr = await _run(
        "flake-edit",
        "--flake",
        str(source / "flake.nix"),
        "--lock-file",
        str(source / "flake.lock"),
        "--non-interactive",
        "--no-cache",
        "--no-lock",
        *args,
        env={"NO_COLOR": "1"},
    )
    return code, stdout + stderr


async def _edit_and_lock(
    source: Path, edits: list[list[str]], store: Path, credential: FetchCredential | None
) -> tuple[SkillsFlakeEdit | None, str]:
    """*source*'s flake.nix and lock after the flake-edit commands *edits* and `nix flake lock`, with the log.

    The lock fetches into the throwaway *store*, for the reasons `update_input` gives: the new input is whatever the
    user named, and Nix's fetcher cache would hand one user the head of a private repository another user fetched.
    """
    log = ""
    for edit in edits:
        code, output = await _flake_edit(source, *edit)
        log += output
        if code != 0:
            return None, log
    code, _, lock_log = await _run_in(store, "nix", "flake", "lock", f"path:{source}", credential=credential)
    log += lock_log
    if code != 0:
        return None, log
    return SkillsFlakeEdit(flake=(source / "flake.nix").read_text(), lock=(source / "flake.lock").read_text()), log


async def install_skill(
    source: Path, name: str, ref: str, system: str, store: Path, credential: FetchCredential | None
) -> SkillInstall:
    """A dry run of listing the flake *ref* as skill *name* in the skills flake in *source*, which it edits.

    flake-edit adds the input with both follows, Nix locks it (`_edit_and_lock`), and the new skill's package is
    evaluated and its skill directory built (it only copies files), as a build would, for the preview.
    """
    edit, log = await _edit_and_lock(
        source,
        [
            ["add", "--", name, ref],
            ["add-follow", f"{name}.nixpkgs", "nixpkgs"],
            ["add-follow", f"{name}.carapace", "carapace"],
        ],
        store,
        credential,
    )
    if edit is None:
        return SkillInstall(log_tail=_tail(log))
    try:
        # Before anything evaluates it: a path on the builder's own disk would read the builder and land in the
        # store the binary cache serves.
        parse_skills_lock(edit.lock)
    except SkillsFlakeError as exc:
        return SkillInstall(log_tail=_tail(f"{log}\n{exc}"))
    package = f"path:{source}#packages.{system}.{name}"
    code, stdout, eval_log = await _run(
        "nix", "eval", "--json", "--no-update-lock-file", package, "--apply", _INSTALL_PREVIEW, credential=credential
    )
    if code != 0:
        return SkillInstall(log_tail=_failure_log(f"{log}\n{eval_log}"))
    evaluated = json.loads(stdout)
    try:
        skill = SkillPreview.model_validate(evaluated["skill"])
    except ValidationError as exc:
        return SkillInstall(log_tail=_tail(f"The skill declares what this builder cannot read: {exc}"))
    skill_md = None
    if evaluated["skillDir"] is not None:
        code, _, dir_log = await _run(
            "nix", "build", "--no-update-lock-file", "--no-link", f"{package}.skillDir", credential=credential
        )
        if code != 0:
            return SkillInstall(log_tail=_failure_log(f"{log}\n{dir_log}"))
        try:
            skill_md = _skill_docs({"skillDir": evaluated["skillDir"]}).skill_md
        except (SkillFileError, OSError, UnicodeDecodeError) as exc:
            return SkillInstall(log_tail=f"Cannot read the skill directory: {exc}")
    return SkillInstall(preview=InstallPreview(edit=edit, skill=skill, skill_md=skill_md), log_tail=_tail(log))


async def uninstall_skill(
    source: Path, name: str, system: str, store: Path, credential: FetchCredential | None
) -> SkillUninstall:
    """A dry run of removing skill *name* from the skills flake in *source*, which it edits.

    flake-edit removes the input but leaves an override of it in the outputs, and `skillsFlake` fails every skill
    over an override of an attribute that is no input. The names of the manifests evaluate the flake that far,
    without any skill.
    """
    edit, log = await _edit_and_lock(source, [["remove", "--", name]], store, credential)
    if edit is None:
        return SkillUninstall(log_tail=_tail(log))
    code, _, eval_log = await _run(
        "nix",
        "eval",
        "--json",
        "--no-update-lock-file",
        f"path:{source}#manifests.{system}",
        "--apply",
        "builtins.attrNames",
        credential=credential,
    )
    if code != 0:
        return SkillUninstall(log_tail=_tail(f"{log}\n{eval_log}"))
    return SkillUninstall(edit=edit, log_tail=_tail(log))


# What a catalog's skill says of itself, from `passthru.carapace` alone: no configuration, and `or null` for helpers
# older than mkSkill's description or icon. `tryEval` keeps one throwing skill from hiding the others.
_CATALOG_SKILL = """
package:
let
  c = package.passthru.carapace or { };
  summary = { description = c.description or null; icon = c.icon or null; };
  tried = builtins.tryEval (builtins.deepSeq summary summary);
in
if tried.success then tried.value else { error = "Its package does not evaluate."; }
"""
_CATALOG_SKILLS = f"builtins.mapAttrs (_name: {_CATALOG_SKILL})"
# A skill's error is a tooltip, not a build log.
_SKILL_ERROR_CHARS = 2000


# What `nix flake metadata` says when the reference's folder has no flake.nix.
_NO_FLAKE = "/flake.nix' does not exist"


async def read_catalog(
    ref: str, system: str, store: Path, known: str | None, credential: FetchCredential | None
) -> CatalogResult:
    """The skills the catalog *ref* lists (a flake written with `skillsFlake`), and what each says of itself.

    `nix flake metadata` resolves *ref* in the throwaway *store* with a fetcher cache of its own, for the reasons
    `update_input` gives: a catalog follows a branch, and a shared cache would hand the head of a private repository
    to anyone who names it. With the locked URL that fetch proved readable, the skills evaluate in the daemon's store,
    as a build of a locked input does; not at all when *known* already names that URL. One evaluation for all, and a
    skill each only when that fails: `tryEval` catches a throw but not a failed fetch or a missing attribute.
    """
    if reads_local_disk(ref):
        return CatalogResult(log_tail=f"{ref} names a path on the builder's disk; a catalog is a remote flake.")
    code, stdout, log = await _run_in(
        store, "nix", "flake", "metadata", "--json", "--no-update-lock-file", ref, credential=credential
    )
    if code != 0:
        if _NO_FLAKE in log:
            # The usual mistake, a repository or folder that holds skills but no skills flake; Nix only names a path.
            return CatalogResult(
                log_tail=f"{ref} has no flake.nix. A catalog is a skills flake: a flake.nix written with "
                "carapace.lib.skillsFlake, and its flake.lock. Name the folder that holds it in the URL "
                f"(…/owner/repo/skills) or with ?dir=.\n\n{_tail(log)}"
            )
        return CatalogResult(log_tail=_tail(log))
    metadata = json.loads(stdout)
    if "locks" not in metadata:
        return CatalogResult(log_tail=f"{ref} has no flake.lock; a catalog is a skills flake with its lock committed.")
    lock = json.dumps(metadata["locks"])
    try:
        # Before anything evaluates it: a path on the builder's own disk would read the builder. The catalog itself
        # too, which an indirect reference (`flake:foo`) resolves through the builder's registries.
        refuse_builder_local(ref, {"locked": metadata["locked"], "original": metadata["original"]})
        listed = parse_skills_lock(lock)
    except SkillsFlakeError as exc:
        return CatalogResult(log_tail=str(exc))
    url = metadata["url"]
    listing = CatalogListing(
        locked_url=url, locked=metadata["locked"], original=metadata["original"], lock=lock, skills=None
    )
    if url == known:
        return CatalogResult(listing=listing)
    packages = f"{url}#packages.{system}"
    code, stdout, _ = await _run(
        "nix", "eval", "--json", "--no-update-lock-file", packages, "--apply", _CATALOG_SKILLS, credential=credential
    )
    if code == 0:
        # The lock names the skills; a flake that is no skills flake has packages that are none (`default`).
        evaluated = json.loads(stdout)
        missing = CatalogSkill(error=f"The catalog has no packages.{system}.<name> for it; is it a skillsFlake?")
        skills = {
            skill.name: CatalogSkill.model_validate(evaluated[skill.name]) if skill.name in evaluated else missing
            for skill in listed
        }
    else:
        skills = {skill.name: await _catalog_skill(packages, skill.name, credential) for skill in listed}
    return CatalogResult(listing=listing.model_copy(update={"skills": skills}))


async def _catalog_skill(packages: str, name: str, credential: FetchCredential | None) -> CatalogSkill:
    code, stdout, log = await _run(
        "nix",
        "eval",
        "--json",
        "--no-update-lock-file",
        f"{packages}.{name}",
        "--apply",
        _CATALOG_SKILL,
        credential=credential,
    )
    if code != 0:
        return CatalogSkill(error=log.strip()[-_SKILL_ERROR_CHARS:])
    return CatalogSkill.model_validate_json(stdout)

"""Wire format between the Carapace server and the skill builder."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# A sha256 over everything a skill's build depends on, computed by the server (`skill_builds.build_key`).
BuildKey = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
# An attribute of `packages.<system>` in skills/flake.nix. It ends up in a flake reference, so no dots or quotes.
SKILL_NAME_PATTERN = r"[A-Za-z_][A-Za-z0-9_'-]*"
SkillName = Annotated[str, StringConstraints(pattern=f"^{SKILL_NAME_PATTERN}$")]

# A flake reference to install a skill from, passed to flake-edit as an argument: no whitespace, and no leading `-`,
# which would read as an option.
FlakeRef = Annotated[str, StringConstraints(pattern=r"^[^\s-]\S*$")]

# Sandboxes reach the builder's binary cache under this name through their session proxy, which
# maps it to the cache listener (`.internal` is reserved for private use, so it never collides).
CACHE_HOST = "cache.carapace.internal"

# The only requests the cache listener answers and the proxy forwards: the cache info, narinfos
# (Nix base32 store hashes), and NARs, the builder's own or an upstream's. NAR names are Nix base32
# hashes too (32 characters from harmonia, 52 for an upstream's sha256): a sandbox-chosen name goes
# on to the upstreams, so its length bounds what a request can carry there.
_BASE32 = "[0-9a-df-np-sv-z]"
_CACHE_PATH = re.compile(
    rf"^/(nix-cache-info|{_BASE32}{{32}}\.narinfo|(upstream/[0-9]+/)?nar/{_BASE32}{{32,52}}\.nar(\.(xz|zst|bz2|br))?)$"
)


def cache_path_allowed(path: str) -> bool:
    """Whether *path* (without query) is one of the binary cache requests."""
    return _CACHE_PATH.fullmatch(path) is not None


class FetchCredential(BaseModel):
    """A token the fetchers of one nix invocation may present to *host*: the knowledge remote's, for the same host."""

    # A validation error would otherwise quote the token.
    model_config = ConfigDict(hide_input_in_errors=True)

    # A host name, with ":port" when the remote has one. Both end up in git and Nix settings, so no whitespace:
    # a newline in the token would add a setting of the token owner's choice to that invocation's NIX_CONFIG.
    host: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9.-]+(:[0-9]+)?$")]
    token: Annotated[str, StringConstraints(pattern=r"^\S+$")] = Field(repr=False)


class UpstreamCache(BaseModel):
    url: str
    public_key: str


class SettingDeclaration(BaseModel):
    """A setting a skill declares (`mkSkill { settings }`), independent of any instance's value."""

    type: Literal["str", "int", "bool"]
    description: str = ""
    # None when the setting has no default; Nix's str, int and bool admit no null.
    default: str | int | bool | None = None


class CredentialSlotDeclaration(BaseModel):
    """A credential slot a skill declares (`mkSkill { credentials }`); config.json binds it to a vault entry."""

    type: str
    description: str = ""


class SkillDeclarations(BaseModel):
    """`passthru.carapace` of a skill package: what an instance configures, without any instance's values."""

    settings: dict[str, SettingDeclaration]
    credentials: dict[str, CredentialSlotDeclaration]


class BuildResult(BaseModel):
    key: BuildKey
    skill: SkillName
    state: Literal["succeeded", "failed"]
    # Every output of `packages.<system>.<skill>`; empty for a failed build.
    store_paths: list[str] = []
    # `manifests.<system>.<skill>` of the skills flake as JSON, written by `skillsFlake`; also there for a build
    # that failed after it evaluated, None when absent.
    metadata: Any = None
    # Its `skillDir`, the skill directory in the store, and what is in it, read before the commands build,
    # so a failed build has them too. None and empty for a package from helpers without `src`.
    skill_dir: str | None = None
    skill_md: str | None = None
    skill_files: list[str] = []
    # The end of the evaluation and build output, for showing why a build failed.
    log_tail: str = ""
    # What the package declares, evaluated without this instance's values, so it is there when the manifest
    # fails for a missing or wrong value; None when the package itself does not evaluate.
    declarations: SkillDeclarations | None = None


class InputUpdate(BaseModel):
    # The lock `nix flake update <input>` writes for the skills flake; None when that failed.
    lock: str | None = None
    # The end of its output, for showing why it failed.
    log_tail: str = ""
    # Whether the update changes the input's skill directory; None for a local (`path`) input, whose own
    # directory is in the knowledge repo, and when the update failed.
    skill_dir_changed: bool | None = None


class UpdatedLocks(BaseModel):
    # Per input of skills/flake.nix that was asked about.
    inputs: dict[SkillName, InputUpdate]


class SkillsFlakeEdit(BaseModel):
    """skills/flake.nix and flake.lock as an install or uninstall dry run left them."""

    flake: str
    lock: str


class CommandNeedsPreview(BaseModel):
    """What a command needs for the settings' defaults, with slot names where the manifest has bindings."""

    domains: list[str]
    credentials: list[str]
    oauth: list[str]
    tunnels: list[str]


class CommandPreview(BaseModel):
    description: str
    mcp: bool = False
    # None when the needs depend on a setting without a default; *depends_on* then names those settings.
    needs: CommandNeedsPreview | None = None
    depends_on: list[str] = []


class SkillPreview(BaseModel):
    """`passthru.carapace` of a skill to install, resolved for its settings' defaults: what it would do once listed."""

    description: str
    icon: str | None = None
    settings: dict[str, SettingDeclaration]
    credentials: dict[str, CredentialSlotDeclaration]
    commands: dict[str, CommandPreview]


class InstallPreview(BaseModel):
    edit: SkillsFlakeEdit
    skill: SkillPreview
    # The SKILL.md of its skill directory; None for helpers without one.
    skill_md: str | None


class SkillInstall(BaseModel):
    # None when the dry run failed (fetching, locking or evaluating); log_tail says why.
    preview: InstallPreview | None = None
    log_tail: str = ""


class SkillUninstall(BaseModel):
    # None when the dry run failed; log_tail says why.
    edit: SkillsFlakeEdit | None = None
    log_tail: str = ""


class CatalogSkill(BaseModel):
    """What a catalog says of one of its skills, from `passthru.carapace`: none of this instance's configuration."""

    # None from helpers older than mkSkill's description and icon.
    description: str | None = None
    icon: str | None = None
    # Why its package does not evaluate; empty when it does.
    error: str = ""


class CatalogListing(BaseModel):
    # `nix flake metadata`'s locked URL of the catalog: the version this listing describes.
    locked_url: str
    # Its locked attributes (type, owner, repo, dir, rev, …), and those of the reference as written (with its branch
    # or tag).
    locked: dict[str, Any]
    original: dict[str, Any]
    # The catalog's flake.lock, which lists its skills and where each comes from.
    lock: str
    # Per skill; None when the request named this locked URL as known, so nothing was evaluated.
    skills: dict[SkillName, CatalogSkill] | None


class CatalogResult(BaseModel):
    # None when the catalog could not be fetched, locked or read; log_tail says why.
    listing: CatalogListing | None = None
    log_tail: str = ""


class Roots(BaseModel):
    # The build keys of the skills at the current heads of all knowledge repos.
    keys: list[BuildKey]


class GcResult(BaseModel):
    # Keys whose results and GC roots were dropped because no head referenced them for the grace period.
    dropped: list[str]
    log_tail: str


class BuilderInfo(BaseModel):
    # The Nix system the builder builds for, e.g. `x86_64-linux`.
    system: str
    # What sandboxes trust for paths from the builder's cache: its own key and the upstreams'.
    cache_public_keys: list[str]

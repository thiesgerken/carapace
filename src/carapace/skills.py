from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import SplitResult, urlencode, urlsplit, urlunsplit


class SkillsFlakeError(ValueError):
    """`skills/flake.nix` or its lock is missing or unreadable, so the repo has no skills."""


# The inputs of skills/flake.nix that every skill follows; all other inputs are skills.
SHARED_INPUTS = frozenset({"nixpkgs", "carapace"})
_FIX = "List the skills in skills/flake.nix and run `nix flake lock ./skills` (docs/skill-flakes.md)."


@dataclass(frozen=True, slots=True)
class OriginLink:
    """A page of a skill's source in a browser, for the flake types whose URLs are known without guessing the forge."""

    url: str
    # host/owner/repo, the short name the link shows.
    label: str
    # The flake's subdirectory in the repository, if it is not at the root.
    dir: str | None
    # The branch or tag the flake reference names; None when it follows the default branch.
    ref: str | None


@dataclass(frozen=True, slots=True)
class SkillRepo:
    """The repository a skill comes from, whatever ref, commit or subdirectory: skills from one repository share it."""

    # host/owner/repo where a browser URL is known, else the flake reference without ref, rev and dir.
    label: str
    # The repository's root page; None for sources without a known browser URL (git+ssh, tarballs).
    url: str | None


@dataclass(frozen=True, slots=True)
class ListedSkill:
    """An input of skills/flake.nix: a skill, named by its attribute."""

    name: str
    # Below skills/, for a `path:` input; None for a flake from elsewhere.
    directory: PurePosixPath | None
    # Where it comes from: `./<dir>` for a local skill, the flake reference it was written as otherwise.
    origin: str
    # The commit and its time the lock pins; None for a local skill, which the lock does not pin.
    locked_rev: str | None
    locked_at: datetime | None
    # None for a local skill and for sources without a known browser URL (git+ssh, tarballs, indirect flakes).
    origin_link: OriginLink | None
    # None for a local skill.
    source: SkillRepo | None
    # The flake's subdirectory in that repository (`?dir=`); None at its root and for a local skill.
    subdir: str | None


def parse_skills_lock(text: str) -> list[ListedSkill]:
    """The skills `skills/flake.lock` lists, sorted by name.

    The lock and not the flake: the server never evaluates Nix, and the lock holds every input the builder builds.
    """
    try:
        lock = json.loads(text)
        nodes = lock["nodes"]
        inputs = nodes[lock["root"]].get("inputs", {})
        for node_id, node in nodes.items():
            if node_id != lock["root"]:
                _refuse_builder_local(node_id, node)
                _refuse_without_nar_hash(node_id, node)
        skills = [
            _listed_skill(name, nodes[node]) for name, node in sorted(inputs.items()) if name not in SHARED_INPUTS
        ]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SkillsFlakeError(f"skills/flake.lock is not a flake lock file ({exc}). {_FIX}") from exc
    return skills


def _listed_skill(name: str, node: dict[str, Any]) -> ListedSkill:
    locked = node["locked"]
    original = node.get("original", locked)
    directory = _local_directory(name, node)
    modified = locked.get("lastModified")
    return ListedSkill(
        name=name,
        directory=directory,
        origin=f"./{directory}" if directory is not None else flake_ref(original),
        locked_rev=locked.get("rev"),
        locked_at=datetime.fromtimestamp(modified, UTC) if modified is not None else None,
        origin_link=origin_link(locked, original),
        source=skill_source(locked),
        subdir=None if directory is not None else flake_subdir(locked, original),
    )


def origin_link(locked: dict[str, Any], original: dict[str, Any]) -> OriginLink | None:
    """Where a browser shows the locked source: the locked commit's tree on GitHub and GitLab, else a repo's root.

    A plain `git+https` URL may be any forge, so it links the repository and never guesses a forge's tree URL.
    """
    subdir = flake_subdir(locked, original)
    # ponytail: the lock doesn't say which branch is a repo's default, so main and master count as the default and
    # get no badge; any other named branch or tag does.
    ref = original.get("ref")
    if ref is not None and ref.removeprefix("refs/heads/") in ("main", "master"):
        ref = None
    repo = _browsable_repo(locked)
    if repo is None:
        return None
    label, url = repo
    if locked["type"] in ("github", "gitlab"):
        tree = "tree" if locked["type"] == "github" else "-/tree"
        url = f"{url}/{tree}/{locked['rev']}" + (f"/{subdir}" if subdir else "")
    return OriginLink(url=url, label=label, dir=subdir, ref=ref)


def flake_subdir(locked: dict[str, Any], original: dict[str, Any]) -> str | None:
    """The flake's subdirectory in its repository, `?dir=` of its reference."""
    return original.get("dir") or locked.get("dir")


def skill_source(locked: dict[str, Any]) -> SkillRepo | None:
    """The repository a locked input comes from; None for a local skill, which comes from this repo."""
    if locked["type"] == "path":
        return None
    if (repo := _browsable_repo(locked)) is not None:
        label, url = repo
        return SkillRepo(label=label, url=url)
    attributes = {key: value for key, value in locked.items() if key not in ("ref", "rev", "dir")}
    if attributes["type"] == "git":
        # A locked git URL may carry the ref as a query, as in `?ref=main`.
        attributes["url"] = urlunsplit(urlsplit(attributes["url"])._replace(query=""))
    return SkillRepo(label=flake_ref(attributes), url=None)


def _browsable_repo(locked: dict[str, Any]) -> tuple[str, str] | None:
    """The repository's host/path label and root page, for GitHub, GitLab and any `git+https` URL; None otherwise."""
    match locked["type"]:
        case "github" | "gitlab" as forge:
            host = locked.get("host") or f"{forge}.com"
            # A GitLab subgroup is written owner%2Fsubgroup in a flake reference.
            repo = f"{locked['owner']}/{locked['repo']}".replace("%2F", "/")
            return f"{host}/{repo}", f"https://{host}/{repo}"
        case "git":
            parts = urlsplit(locked["url"])
            if parts.scheme != "https" or parts.hostname is None:
                return None
            host = _host_and_port(parts)
            path = parts.path.strip("/")
            return f"{host}/{path.removesuffix('.git')}", f"https://{host}/{path}"
        case _:
            return None


def _host_and_port(parts: SplitResult) -> str:
    """The URL's host and port without its userinfo: a token in a git URL must not reach a UI, a log or the agent."""
    assert parts.hostname is not None, f"no host in {parts.geturl()!r}"
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return host + (f":{parts.port}" if parts.port else "")


def flake_ref(attributes: dict[str, Any]) -> str:
    """The flake reference a lock entry's attributes stand for, e.g. `github:owner/repo/ref?dir=sub`."""
    kind = attributes["type"]
    query = {key: attributes[key] for key in ("dir",) if key in attributes}
    match kind:
        case "github" | "gitlab" | "sourcehut":
            ref = attributes.get("ref") or attributes.get("rev")
            base = f"{kind}:{attributes['owner']}/{attributes['repo']}" + (f"/{ref}" if ref else "")
            # A self-hosted forge: without it the reference would resolve to the public one.
            query = {key: attributes[key] for key in ("host",) if key in attributes} | query
        case "git":
            base = f"git+{_without_userinfo(attributes['url'])}"
            query = {key: attributes[key] for key in ("ref", "rev") if key in attributes} | query
        case "path":
            base = f"path:{attributes['path']}"
        case "indirect":
            base = attributes["id"]
        case _:
            # tarball, file, mercurial: their URL says it.
            base = _without_userinfo(attributes["url"]) if "url" in attributes else kind
    return f"{base}?{urlencode(query, safe='/')}" if query else base


def _without_userinfo(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(netloc=_host_and_port(parts))) if parts.hostname is not None else url


def _refuse_builder_local(node_id: str, node: dict[str, Any]) -> None:
    """Any node, nested ones and nixpkgs included: a path on the builder's own disk would read the builder,
    not this repo, and land in the shared store the binary cache serves."""
    for attributes in (node["locked"], node.get("original") or {}):
        if (
            (attributes.get("type") == "path" and str(attributes.get("path", "")).startswith("/"))
            or attributes.get("type") == "file"
            or str(attributes.get("url", "")).startswith("file:")
        ):
            raise SkillsFlakeError(
                f"input {node_id}: an absolute path, file: or git+file: input reads the builder's disk; "
                "use path:./<dir> for a skill in this repo or a remote flake reference"
            )


def _refuse_without_nar_hash(node_id: str, node: dict[str, Any]) -> None:
    """Any node but a local skill's, nested ones included: a `rev` alone counts as locked, and the builder's
    fetcher cache serves a commit another user's token fetched without asking the forge. With the `narHash`
    required, using a private input takes reading a lock that uses it. `nix flake lock` always writes one;
    a local skill's `path:./<dir>` node has none and comes from this repo anyway."""
    locked = node["locked"]
    if locked["type"] != "path" and "narHash" not in locked:
        raise SkillsFlakeError(f"input {node_id}: its lock entry has no narHash; lock it again with nix flake lock")


def _local_directory(name: str, node: dict[str, Any]) -> PurePosixPath | None:
    locked = node["locked"]
    if locked["type"] != "path":
        return None
    directory = posixpath.normpath(locked["path"])
    if directory == "." or directory.startswith(".."):
        raise SkillsFlakeError(f"skill {name}: a local skill is a directory below skills/, not {locked['path']!r}")
    return PurePosixPath(directory)


# References that read the disk of whoever fetches them: path:, file:, git+file:, tarball+file:, or a plain path.
_LOCAL_REF = re.compile(r"^(path:|[a-z+]*file:|[./~])")


def reads_local_disk(ref: str) -> bool:
    """Whether the flake reference *ref* names something on the fetching machine's own disk, the builder's."""
    return _LOCAL_REF.match(ref) is not None


def read_skills_flake(skills_dir: Path) -> list[ListedSkill]:
    """The skills of *skills_dir*'s flake. Without `flake.nix` a repo has no skills: there is no other discovery."""
    if not (skills_dir / "flake.nix").is_file():
        raise SkillsFlakeError(f"skills/flake.nix is missing, so this knowledge repo has no skills. {_FIX}")
    lock = skills_dir / "flake.lock"
    if not lock.is_file():
        raise SkillsFlakeError(f"skills/flake.lock is missing. {_FIX}")
    return parse_skills_lock(lock.read_text())

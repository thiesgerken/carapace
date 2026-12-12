"""Run standalone as Git's pre-receive hook using only the standard library.

Do not import carapace: the installed hook runs outside the package and must not
load the server or its dependencies.
"""

from __future__ import annotations

import json
import os
import resource
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from http.client import HTTPConnection, HTTPException
from io import TextIOWrapper

# What a push changes can be arbitrarily large, and the hook runs in the server's container. So the hook reads
# git's output as a stream, sends at most this much of it, and says how much it left out.
_MAX_DIFF_CHARS = 8192
_MAX_COMMITS_CHARS = 8192
_MAX_PATHS_CHARS = 16 * 1024
_MAX_DIRECTORIES = 20
_MAX_ARTIFACTS = 1000
_MAX_FLAKE_LOCKS = 50
_MAX_FLAKE_LOCK_PATHS = 200
# Both sides of all locks together; a lock with hundreds of inputs takes a few hundred KiB.
_MAX_FLAKE_LOCK_BYTES = 2 * 1024 * 1024
_MAX_SKIPPED_LOCK_CHARS = 4 * 1024
# A record is one path with its metadata, and PATH_MAX is 4096: no checkout could hold a longer path.
_MAX_RECORD_BYTES = 4096

# For the hook and each git process it starts. Git keeps the messages of all commits it walks, so many large ones add
# up although each stays below the allocation limit of `git/http.py`.
_MAX_MEMORY_BYTES = 256 * 1024 * 1024

# A `.gitmodules` in the repo can otherwise make git leave out changed submodules.
_DIFF = ("diff", "--ignore-submodules=none")


def _git(*args: str | bytes) -> str:
    return subprocess.check_output(["git", *args], encoding="utf-8", errors="replace")


def _records(*args: str) -> Iterator[bytes]:
    """The NUL-terminated records git prints for *args*, read as they come."""
    with subprocess.Popen(["git", *args], stdout=subprocess.PIPE) as git:
        assert git.stdout is not None
        pending = b""
        while chunk := git.stdout.read(64 * 1024):
            *records, pending = (pending + chunk).split(b"\0")
            if any(len(record) > _MAX_RECORD_BYTES for record in (*records, pending)):
                sys.exit("DENIED: the push contains a path longer than 4 KiB")
            yield from records
    if git.returncode != 0:
        raise subprocess.CalledProcessError(git.returncode, git.args)


def _head(limit: int, *args: str) -> tuple[str, bool]:
    """The first *limit* characters git prints for *args*, and whether there was more."""
    with subprocess.Popen(["git", *args], stdout=subprocess.PIPE) as git:
        assert git.stdout is not None
        # newline="" keeps a carriage return in a pushed file from becoming a line break that forges a diff line.
        text = TextIOWrapper(git.stdout, encoding="utf-8", errors="replace", newline="").read(limit + 1)
        if len(text) > limit:
            # The exit status of a git stopped here says nothing about what was read.
            git.kill()
            return text[:limit], True
    if git.returncode != 0:
        raise subprocess.CalledProcessError(git.returncode, git.args)
    return text, False


def _oversized_artifacts(commit: str) -> list[str]:
    sizes: dict[str, int] = {}
    # Inspect the incoming tree; NUL delimiters keep filenames from altering totals.
    for entry in _records("ls-tree", "-r", "-l", "-z", commit, "--", "artifacts/"):
        metadata, path = entry.decode(errors="replace").split("\t", 1)
        _mode, object_type, _sha, byte_size = metadata.split()
        if object_type != "blob":
            continue
        artifact, separator, _relative_path = path.removeprefix("artifacts/").partition("/")
        if separator:
            sizes[artifact] = sizes.get(artifact, 0) + int(byte_size)
    return [artifact for artifact in sorted(sizes) if sizes[artifact] > 10 * 1024 * 1024]


def _new_branch_base(new: str) -> str | None:
    """The commit a new branch forked off the default branch, or None without shared history.

    Everything up to it is in the repo already. Reviewing from the empty tree instead would bury the
    branch's own change under the whole repo, session archives included, and hold all of it in memory.
    """
    default_ref = f"refs/heads/{os.environ['CARAPACE_DEFAULT_BRANCH']}"
    # For the first push to an empty repo, all content is new.
    if subprocess.run(["git", "show-ref", "--verify", "--quiet", default_ref]).returncode != 0:
        return None
    done = subprocess.run(["git", "merge-base", default_ref, new], stdout=subprocess.PIPE, encoding="utf-8")
    # 1 stands for an unrelated history, anything else for a failure, e.g. at the memory limit.
    if done.returncode not in (0, 1):
        raise subprocess.CalledProcessError(done.returncode, done.args)
    return done.stdout.strip() or None


@dataclass
class _TouchedPath:
    path: str
    # None for a file that git treats as binary.
    added: int | None
    removed: int | None

    @property
    def chars(self) -> int:
        return len(json.dumps(self.path))


@dataclass
class _Directory:
    """The touched paths below one top-level directory; *kept* holds no more than the whole list could."""

    kept: list[_TouchedPath] = field(default_factory=list)
    kept_chars: int = 0
    total: int = 0

    def add(self, touched: _TouchedPath) -> None:
        self.total += 1
        if self.kept_chars + touched.chars <= _MAX_PATHS_CHARS:
            self.kept.append(touched)
            self.kept_chars += touched.chars


@dataclass
class _Touched:
    # By name; "" holds the files at the top level, None what is in none of the directories told apart.
    directories: dict[str | None, _Directory] = field(default_factory=dict)
    # Over all touched paths; None once there are too many to list.
    artifacts: set[str] | None = field(default_factory=set)
    flake_locks: list[bytes] = field(default_factory=list)
    more_flake_locks: int = 0

    def directory_of(self, path: str) -> _Directory:
        top_level, separator, _ = path.partition("/")
        name = top_level if separator else ""
        # 255 bytes is the longest name that file systems take.
        if name not in self.directories and (len(self.directories) >= _MAX_DIRECTORIES or len(name) > 255):
            return self.directories.setdefault(None, _Directory())
        return self.directories.setdefault(name, _Directory())


def _touched(base: str, new: str) -> _Touched:
    touched = _Touched()
    # Without rename detection, a rename lists both of its paths.
    for record in _records(*_DIFF, "--numstat", "-z", "--no-renames", base, new):
        added, removed, raw_path = record.split(b"\t", 2)
        path = raw_path.decode(errors="replace")
        # Git prints "-" for a file it treats as binary.
        counts = [None if count == b"-" else int(count) for count in (added, removed)]
        touched.directory_of(path).add(_TouchedPath(path, *counts))

        if path.startswith("artifacts/") and touched.artifacts is not None:
            touched.artifacts.add(path.split("/", 2)[1])
            if len(touched.artifacts) > _MAX_ARTIFACTS:
                touched.artifacts = None

        if raw_path == b"flake.lock" or raw_path.endswith(b"/flake.lock"):
            if len(touched.flake_locks) < _MAX_FLAKE_LOCK_PATHS:
                touched.flake_locks.append(raw_path)
            else:
                touched.more_flake_locks += 1
    return touched


def _listed_paths(
    directories: dict[str | None, _Directory],
) -> tuple[list[_TouchedPath], list[dict[str, object]]]:
    """The touched paths to list, and per directory how many are not.

    The directories share the list evenly, so many changes in one cannot hide those in another.
    """
    listed: list[_TouchedPath] = []
    left_out: list[dict[str, object]] = []
    budget = _MAX_PATHS_CHARS
    # The smallest first: what they leave of their share goes to the larger ones.
    by_size = sorted(directories.items(), key=lambda item: item[1].kept_chars)
    for position, (name, directory) in enumerate(by_size):
        share = budget // (len(by_size) - position)
        fitting = 0
        for touched in directory.kept:
            if touched.chars <= share:
                share -= touched.chars
                budget -= touched.chars
                listed.append(touched)
                fitting += 1
        if fitting < directory.total:
            left_out.append({"directory": name, "count": directory.total - fitting})
    return sorted(listed, key=lambda touched: touched.path), left_out


def _file_at(commit: str | None, path: bytes) -> tuple[str, int] | None:
    """Object ID and size of the file at *path*, or None if there is none."""
    if commit is None:
        return None
    entry = _git("--literal-pathspecs", "ls-tree", "-l", "-z", commit, "--", path)
    if not entry:
        return None
    _mode, object_type, object_id, byte_size = entry.split("\t", 1)[0].split()
    return (object_id, int(byte_size)) if object_type == "blob" else None


def _flake_locks(old: str | None, new: str, paths: list[bytes]) -> tuple[list[dict[str, str | None]], list[str]]:
    """Both sides of the changed locks at *paths* for the server to render, and the paths of those that did not fit.

    The incoming objects are only visible inside this hook, so the hook has to send the contents.
    """
    locks: list[dict[str, str | None]] = []
    skipped: list[str] = []
    budget = _MAX_FLAKE_LOCK_BYTES
    for raw_path in paths:
        path = raw_path.decode(errors="replace")
        if len(locks) == _MAX_FLAKE_LOCKS:
            skipped.append(path)
            continue
        before, after = _file_at(old, raw_path), _file_at(new, raw_path)
        byte_size = sum(side[1] for side in (before, after) if side is not None)
        if byte_size > budget:
            skipped.append(path)
            continue
        budget -= byte_size
        contents = [None if side is None else _git("cat-file", "blob", side[0]) for side in (before, after)]
        locks.append({"path": path, "old": contents[0], "new": contents[1]})
    return locks, skipped


def _named(paths: list[str], budget: int) -> list[str]:
    named: list[str] = []
    for path in paths:
        budget -= len(json.dumps(path))
        if budget < 0:
            break
        named.append(path)
    return named


def _printable(text: str) -> str:
    """*text* with control characters replaced: a commit subject must not forge a line or reorder the text around it.

    Line breaks separate the commits, and the zero-width joiner is part of many emoji.
    """
    return "".join(char if char.isprintable() or char in "\n\u200d" else "\ufffd" for char in text)


def _pushed_change(base: str | None, new: str) -> dict[str, object]:
    """What the server needs to review *new* against *base* (None: against nothing)."""
    commit_range = new if base is None else f"{base}..{new}"
    base_tree = _git("hash-object", "-t", "tree", os.devnull).strip() if base is None else base

    commits, _ = _head(_MAX_COMMITS_CHARS, "log", "--oneline", commit_range)
    diff, diff_truncated = _head(_MAX_DIFF_CHARS, *_DIFF, base_tree, new)
    touched = _touched(base_tree, new)
    paths, paths_left_out = _listed_paths(touched.directories)
    flake_locks, skipped_locks = _flake_locks(base, new, touched.flake_locks)
    named_locks = _named(skipped_locks, _MAX_SKIPPED_LOCK_CHARS)
    return {
        "commits": _printable(commits.rstrip("\n")),
        # A last line that was cut has no newline and counts as left out.
        "commits_left_out": int(_git("rev-list", "--count", commit_range)) - commits.count("\n"),
        "paths": [asdict(touched) for touched in paths],
        "paths_left_out": paths_left_out,
        "artifacts": None if touched.artifacts is None else sorted(touched.artifacts),
        "diff": diff,
        "diff_truncated": diff_truncated,
        "flake_locks": flake_locks,
        "skipped_flake_locks": named_locks,
        "more_skipped_flake_locks": touched.more_flake_locks + len(skipped_locks) - len(named_locks),
    }


def _moved_refs(updates: list[tuple[str, str]]) -> list[str]:
    """The refs that are no longer where the push found them."""
    moved = []
    for old_sha, ref in updates:
        done = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", ref], stdout=subprocess.PIPE, encoding="utf-8"
        )
        if (done.stdout.strip() or "0" * 40) != old_sha:
            moved.append(ref)
    return moved


def main() -> int:
    # macOS refuses a limit this low and would not enforce it.
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_DATA, (_MAX_MEMORY_BYTES, _MAX_MEMORY_BYTES))
    null_sha = "0" * 40
    updates: list[tuple[str, str]] = []
    # The Git HTTP handler supplies the session, default branch, and API port.
    port = int(os.environ.get("CARAPACE_API_PORT", "8320"))

    lines = sys.stdin.readlines()
    for index, line in enumerate(lines):
        old_sha, new_sha, ref = line.split()
        updates.append((old_sha, ref))
        # Other namespaces can change what Git shows here (refs/replace) or what the server compares
        # against (refs/remotes), so accepting them would undermine the review of later pushes.
        if not ref.startswith(("refs/heads/", "refs/tags/")):
            print(f"DENIED: {ref} is neither a branch nor a tag", file=sys.stderr)
            return 1
        # Git resolves a short name to a tag or branch before a remote's branch, here and in every clone.
        # Refs are files, so on a file system that ignores case `MAIN` would also be `main`.
        name = ref.split("/", 2)[2]
        folded = name.casefold()
        default_branch = os.environ["CARAPACE_DEFAULT_BRANCH"]
        shadows_default = folded == default_branch.casefold() and ref != f"refs/heads/{default_branch}"
        if shadows_default or folded == "head" or folded.startswith(("refs/", "origin/")):
            print(f"DENIED: the name {name} is reserved, choose another one", file=sys.stderr)
            return 1
        if new_sha != null_sha:
            oversized = _oversized_artifacts(new_sha)
            for artifact in oversized:
                print(f"DENIED: artifact {artifact} exceeds the 10 MiB directory limit", file=sys.stderr)
            if oversized:
                return 1
        base_sha = _new_branch_base(new_sha) if old_sha == null_sha else old_sha
        payload = {
            "push_id": os.environ["CARAPACE_PUSH_ID"],
            "session_id": os.environ["CARAPACE_SESSION_ID"],
            "ref": ref,
            "is_default_branch": ref.removeprefix("refs/heads/") == os.environ["CARAPACE_DEFAULT_BRANCH"],
            # Its approval lets the server keep its own commits away until git has landed the push.
            "is_last_ref": index == len(lines) - 1,
            "change": _pushed_change(base_sha, new_sha),
        }
        connection = HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            connection.connect()
            # Approval may take arbitrarily long; only connecting has a deadline.
            assert connection.sock is not None
            connection.sock.settimeout(None)
            connection.request(
                "POST",
                "/internal/sentinel/evaluate-push",
                json.dumps(payload).encode(),
                {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            if response.status != 200:
                print(f"DENIED: sentinel API returned HTTP {response.status}", file=sys.stderr)
                return 1
            result = json.load(response)
        except (OSError, HTTPException):
            print("DENIED: failed to reach sentinel API", file=sys.stderr)
            return 1
        finally:
            connection.close()

        if result["verdict"] != "allow":
            print(f"Push rejected: {result['reason']}", file=sys.stderr)
            return 1

    if not updates:
        print("DENIED: no refs received for evaluation", file=sys.stderr)
        return 1
    # A review can take long, and other pushes and the server's own commits go ahead meanwhile. Git updates the working
    # tree before it notices that the branch has moved, and would leave it with the refused content. Since the last
    # approval, nothing else moves the refs until git has ended.
    if moved := _moved_refs(updates):
        print(f"DENIED: {', '.join(moved)} changed during the review; fetch, merge and push again", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

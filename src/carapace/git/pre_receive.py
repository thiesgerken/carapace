"""Run standalone as Git's pre-receive hook using only the standard library.

Do not import carapace: the installed hook runs outside the package and must not
load the server or its dependencies.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from http.client import HTTPConnection, HTTPException


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], encoding="utf-8", errors="replace").rstrip("\n")


def _oversized_artifacts(commit: str) -> list[str]:
    sizes: dict[str, int] = {}
    # Inspect the incoming tree; NUL delimiters keep filenames from altering totals.
    for entry in _git("ls-tree", "-r", "-l", "-z", commit, "--", "artifacts/").split("\0"):
        if not entry:
            continue
        metadata, path = entry.split("\t", 1)
        _mode, object_type, _sha, byte_size = metadata.split()
        if object_type != "blob":
            continue
        artifact, separator, _relative_path = path.removeprefix("artifacts/").partition("/")
        if separator:
            sizes[artifact] = sizes.get(artifact, 0) + int(byte_size)
    return [artifact for artifact in sorted(sizes) if sizes[artifact] > 10 * 1024 * 1024]


def _file_at(commit: str | None, path: str) -> str | None:
    if commit is None:
        return None
    done = subprocess.run(["git", "show", f"{commit}:{path}"], capture_output=True, encoding="utf-8", errors="replace")
    return done.stdout if done.returncode == 0 else None


def _new_branch_base(new: str) -> str | None:
    """The commit a new branch forked off the default branch, or None without shared history.

    Everything up to it is in the repo already. Reviewing from the empty tree instead would bury the
    branch's own change under the whole repo, session archives included, and hold all of it in memory.
    """
    default_ref = f"refs/heads/{os.environ['CARAPACE_DEFAULT_BRANCH']}"
    # Fails for an unrelated history and for the first push to an empty repo: there, all content is new.
    done = subprocess.run(["git", "merge-base", default_ref, new], capture_output=True, encoding="utf-8")
    return done.stdout.strip() if done.returncode == 0 else None


def _flake_locks(old: str | None, new: str) -> list[dict[str, str | None]]:
    """Both sides of every `flake.lock` the push changes; the server renders them for the sentinel.

    The incoming objects are only visible inside this hook, so the hook has to send the contents.
    """
    base = old if old is not None else _git("hash-object", "-t", "tree", os.devnull)
    changed = _git("diff", "--name-only", "-z", base, new).split("\0")
    return [
        {"path": path, "old": _file_at(old, path), "new": _file_at(new, path)}
        for path in changed
        if path == "flake.lock" or path.endswith("/flake.lock")
    ]


def main() -> int:
    null_sha = "0" * 40
    evaluated = False
    # The Git HTTP handler supplies the session, default branch, and API port.
    port = int(os.environ.get("CARAPACE_API_PORT", "8320"))

    for line in sys.stdin:
        old_sha, new_sha, ref = line.split()
        evaluated = True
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
        if base_sha is None:
            changes = _git("log", "--oneline", new_sha)
            empty_tree = _git("hash-object", "-t", "tree", os.devnull)
            diff = _git("diff", empty_tree, new_sha)
        else:
            changes = _git("log", "--oneline", f"{base_sha}..{new_sha}")
            diff = _git("diff", base_sha, new_sha)

        payload = {
            "session_id": os.environ["CARAPACE_SESSION_ID"],
            "ref": ref,
            "is_default_branch": ref.removeprefix("refs/heads/") == os.environ["CARAPACE_DEFAULT_BRANCH"],
            "commits": changes,
            "diff": diff,
            "flake_locks": [] if new_sha == null_sha else _flake_locks(base_sha, new_sha),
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

    if not evaluated:
        print("DENIED: no refs received for evaluation", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

from __future__ import annotations

import asyncio
import os
import re
import socket
import sys
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger

from ..models.git import FileCommit, SessionArtifactChange

# Record separator for the ``git log`` walk in last_commits, keeping records
# distinguishable from the NUL-separated paths. Git does accept a subject containing
# this byte, so split only where a commit header follows: otherwise a single
# `git commit -m "$(printf 'a\001b')"` splits its own record, every path in it is
# dropped, and those entries silently show an older commit.
_LOG_RECORD_SEP = "%x01"
_LOG_RECORD_SPLIT = re.compile(r"\x01(?=[0-9a-f]{40}\x00)")
_ARTIFACT_INDEX = re.compile(r"artifacts/([^/]+)/index\.html")


def _parse_last_commits(out: str, prefix: str) -> dict[str, FileCommit]:
    """Fold a ``git log -z --name-only`` walk into one commit per immediate child."""
    found: dict[str, FileCommit] = {}
    for record in _LOG_RECORD_SPLIT.split(out):
        if not record:
            continue
        fields = record.split("\x00")
        if len(fields) < 4:
            continue
        full, short, timestamp, subject, *paths = fields
        if not full or not short or not timestamp.isdigit():
            continue
        commit = FileCommit(
            hash=full,
            short=short,
            subject=subject,
            committed_at=datetime.fromtimestamp(int(timestamp), tz=UTC),
        )
        for raw in paths:
            path = raw.strip("\n")
            if not path or not path.startswith(prefix):
                continue
            # Fold e.g. "skills/weather/src/x.py" to the "weather" row under "skills/".
            child = path[len(prefix) :].split("/", 1)[0]
            # Commits arrive newest first, so the first one seen wins.
            found.setdefault(child, commit)
    return found


def _log_subjects_as_bullets(subjects_stdout: str) -> str:
    lines = [s.strip() for s in subjects_stdout.split("\n") if s.strip()]
    return "\n".join(f"• {line}" for line in lines)


def trust_repo(repo_dir: Path) -> tuple[str, ...]:
    """Git options that trust *repo_dir* although another user owns it (e.g. a bind-mounted host dir).

    Per invocation, not in the global config: one server process serves several users' repos, and
    outside a container the global config is the operator's ~/.gitconfig.
    """
    return ("-c", f"safe.directory={repo_dir.resolve()}")


class ConcurrentChangeError(RuntimeError):
    """A file changed between reading it and committing a new version of it."""


def parse_author(template: str, *, session_id: str, hostname: str) -> tuple[str, str]:
    """Fill a git author template (``%s`` → *session_id*, ``%h`` → *hostname*) and split it into (name, email)."""
    filled = template.replace("%s", session_id).replace("%h", hostname)
    # Expected format: "Name <email>"
    if "<" in filled and filled.endswith(">"):
        name, _, email = filled.rpartition("<")
        return name.strip(), email.rstrip(">").strip()
    return filled, f"{session_id}@carapace"


class GitStore:
    """Thin wrapper around Git CLI for managing the knowledge repo.

    Uses ``asyncio.create_subprocess_exec`` for non-blocking operations.
    No ``gitpython`` dependency — the ``git`` binary is always available.
    """

    _LOCAL_BRANCH = "main"

    def __init__(
        self,
        repo_dir: Path,
        *,
        remote_branch: str = "main",
        author: str = "carapace <carapace@%h>",
    ) -> None:
        self.repo_dir = repo_dir
        self.remote_branch = remote_branch
        self.author_template = author
        # Held by everything that changes the branch, index or working tree: the server's commits and pulls, and the
        # landing of a sandbox push (GitHttpHandler). Git updates the working tree of a push before it checks that
        # the branch has not moved, so a commit in between would leave the push's content staged.
        self.lock = asyncio.Lock()
        self._remote_configured = False
        self._packed_refs: str | None = None

    # Full names for every branch the store reads: a sandbox may push tags and branches of any name, and Git
    # prefers e.g. refs/tags/origin/main over refs/remotes/origin/main for the short `origin/main`.
    @property
    def _local_ref(self) -> str:
        return f"refs/heads/{self._LOCAL_BRANCH}"

    @property
    def _upstream_ref(self) -> str:
        """The upstream branch as last fetched."""
        return f"refs/remotes/origin/{self.remote_branch}"

    @property
    def remote_configured(self) -> bool:
        return self._remote_configured

    async def _run(self, *args: str, cwd: Path | None = None) -> tuple[int, str]:
        """Run a git command and return ``(exit_code, combined_output)``."""
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        proc = await asyncio.create_subprocess_exec(
            "git",
            *trust_repo(self.repo_dir),
            *args,
            cwd=cwd or self.repo_dir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        stdout, stderr = await proc.communicate()
        code = proc.returncode or 0
        out = stdout.decode(errors="replace").strip()
        err = stderr.decode(errors="replace").strip()
        if err:
            log = logger.warning if code != 0 else logger.debug
            log(f"git {args[0]}: {err}")
        # Combine stdout + stderr so callers can inspect error messages.
        combined = f"{out}\n{err}".strip() if err else out
        return code, combined

    async def ensure_repo(self) -> None:
        """Initialise the Git repo if it doesn't exist yet and install hooks."""
        self.repo_dir.mkdir(parents=True, exist_ok=True)

        git_dir = self.repo_dir / ".git"
        if not git_dir.exists():
            code, out = await self._run("init", "-b", self._LOCAL_BRANCH)
            if code != 0:
                raise RuntimeError(f"git init failed: {out}")
            logger.info(f"initialized knowledge repo at {self.repo_dir}")

            # Set default git config for server-side commits
            author_name, author_email = self._parse_author("server")
            await self._run("config", "user.name", author_name)
            await self._run("config", "user.email", author_email)

            # Enable receive.denyCurrentBranch so pushes to a non-bare repo
            # update the working tree automatically.
            await self._run("config", "receive.denyCurrentBranch", "updateInstead")
        else:
            # Ensure updateInstead is set even on existing repos
            await self._run("config", "receive.denyCurrentBranch", "updateInstead")

        settings = {
            # A replace ref makes Git show another object's content under a commit's hash. Reviews, the
            # working tree and skill builds must all see what a clone gets.
            "core.useReplaceRefs": "false",
            # A pushed branch or tag named HEAD would otherwise add a warning to the output _run() returns.
            "core.warnAmbiguousRefs": "false",
            # Git handles a push in the server's container, so what it takes is limited.
            "receive.maxInputSize": "50m",
            # Keeps every pushed pack instead of unpacking small ones: only then does a refusal name the limit.
            "receive.unpackLimit": "1",
        }
        for key, value in settings.items():
            code, out = await self._run("config", key, value)
            if code != 0:
                raise RuntimeError(f"could not set {key}: {out}")

        self._install_hook()

    def _install_hook(self) -> None:
        """Install or update the pre-receive hook."""
        hooks_dir = self.repo_dir / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        hook_path = hooks_dir / "pre-receive"
        source = Path(__file__).with_name("pre_receive.py").read_text(encoding="utf-8")
        hook_path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
        hook_path.chmod(0o755)
        logger.debug("Installed pre-receive hook")

    def _parse_author(self, session_id: str) -> tuple[str, str]:
        return parse_author(self.author_template, session_id=session_id, hostname=socket.gethostname())

    async def commit(self, change: Callable[[], Iterable[str]], message: str, *, session_id: str = "server") -> bool:
        """Make *change* in the working tree and commit the paths it returns, removals included. Returns True if a
        commit was made."""
        return await self.commit_returning_sha(change, message, session_id=session_id) is not None

    async def commit_returning_sha(
        self, change: Callable[[], Iterable[str]], message: str, *, session_id: str = "server"
    ) -> str | None:
        """Like ``commit``, but returns the new commit's sha (``None`` if nothing was staged).

        *change* runs under the lock too: a push that lands meanwhile refuses a working tree with changes it did not
        expect, or could replace a directory the change writes into with a symlink. The sha is read under the lock as
        well, so it can't be another writer's commit.

        If staging or committing fails, the paths are put back to HEAD: ``git commit`` takes the whole index, so what
        stayed staged would go out with the next writer's commit, and pushes are refused until then.
        """
        async with self.lock:
            paths = list(change())
            try:
                for p in paths:
                    await self._run("add", "--", p)
                if not await self._commit_staged_paths(message, session_id=session_id):
                    return None
            except BaseException:
                for p in paths:
                    await self._restore(p)
                raise
            return await self.head_sha()

    async def commit_replacing(
        self, files: dict[str, str | None], *, unchanged: dict[str, str], message: str, author: str
    ) -> str:
        """Commit *files* (relative path to its new content; None removes the file or directory) by *author*
        ("Name <email>"), if every path in *unchanged* still has that object id at HEAD ("" for absent); raises
        ConcurrentChangeError otherwise.

        On any failure the paths and the index are put back, so the checkout stays clean for pushes. Returns the
        new commit's sha.
        """
        paths = list(files)
        async with self.lock:
            for path, expected in unchanged.items():
                _, current = await self._run("rev-parse", "--verify", "--quiet", f"HEAD:{path}")
                if current != expected:
                    raise ConcurrentChangeError(f"{path} changed in the meantime; nothing was committed")
            try:
                for path, content in files.items():
                    if content is None:
                        code, out = await self._run("rm", "-r", "-q", "--", path)
                    else:
                        (self.repo_dir / path).write_text(content, encoding="utf-8")
                        code, out = await self._run("add", "--", path)
                    if code != 0:
                        raise RuntimeError(f"git {'rm' if content is None else 'add'} failed: {out}")
                code, out = await self._run("commit", "-m", message, "--author", author, "--", *paths)
                if code != 0:
                    raise RuntimeError(f"git commit failed: {out}")
            except BaseException:
                for path in paths:
                    await self._restore(path)
                raise
            logger.info(f"Knowledge commit: {message}")
            sha = await self.head_sha()
            assert sha is not None
            return sha

    async def _restore(self, relative_path: str) -> None:
        """Put the file or directory *relative_path* back to HEAD in the index and the working tree, and remove what
        of it HEAD lacks."""
        await self._run("reset", "-q", "--", relative_path)
        code, _ = await self._run("cat-file", "-e", f"HEAD:{relative_path}")
        if code == 0:
            await self._run("checkout", "--", relative_path)
        await self._run("clean", "-fdq", "--", relative_path)

    async def _commit_staged_paths(self, message: str, *, session_id: str = "server") -> bool:
        """Create a commit from the current index if anything is staged."""

        # Check if there's anything staged
        code, _ = await self._run("diff", "--cached", "--quiet")
        if code == 0:
            # Nothing to commit
            return False

        author_name, author_email = self._parse_author(session_id)
        code, out = await self._run(
            "commit",
            "-m",
            message,
            "--author",
            f"{author_name} <{author_email}>",
        )
        if code != 0:
            raise RuntimeError(f"git commit failed: {out}")

        logger.info(f"Knowledge commit: {message}")
        return True

    async def repack(self) -> None:
        """Pack the repo into one pack with a reachability bitmap, unless its refs are where the last repack left them.

        Every sandbox clone runs pack-objects over the whole history. From a bitmapped pack it sends the stored
        deltas and only walks what came after the bitmap; from loose objects and several packs it redoes that work.
        The repack rewrites the whole pack, so it runs from a periodic sweep rather than after every commit.
        """
        async with self.lock:
            _, refs = await self._run("for-each-ref", "--format=%(objectname) %(refname)")
            if refs == self._packed_refs:
                return
            # -A keeps unreachable objects (loose, for git's own gc to expire) instead of dropping them right away.
            code, out = await self._run("repack", "-A", "-d", "-b", "-q")
            if code != 0:
                # Nothing is lost: the old packs stay until a new one is complete. Clones only get slower.
                logger.error(f"git repack failed in {self.repo_dir}: {out}")
                return
            self._packed_refs = refs

    # ------------------------------------------------------------------
    # Optional external remote management
    # ------------------------------------------------------------------

    async def add_remote(self, url: str, token: str | None = None) -> None:
        """Add or update the ``origin`` remote."""
        # Build authenticated URL if token provided
        if token and "://" in url:
            scheme, rest = url.split("://", 1)
            authed_url = f"{scheme}://x-access-token:{token}@{rest}"
        else:
            authed_url = url

        code, _ = await self._run("remote", "get-url", "origin")
        if code == 0:
            await self._run("remote", "set-url", "origin", authed_url)
        else:
            await self._run("remote", "add", "origin", authed_url)
        self._remote_configured = True
        logger.info(f"Git remote origin set to {url}")

    async def get_remote_url(self) -> str | None:
        """Return the current ``origin`` URL if configured."""
        code, out = await self._run("remote", "get-url", "origin")
        if code != 0:
            return None
        return out or None

    async def restore_remote(self, url: str) -> None:
        """Restore the ``origin`` remote from a previously captured URL."""
        code, _ = await self._run("remote", "get-url", "origin")
        if code == 0:
            await self._run("remote", "set-url", "origin", url)
        else:
            await self._run("remote", "add", "origin", url)
        self._remote_configured = True
        logger.info("Git remote origin restored")

    async def remove_remote(self) -> None:
        """Remove the ``origin`` remote when upstream sync is disabled."""
        code, _ = await self._run("remote", "get-url", "origin")
        if code == 0:
            await self._run("remote", "remove", "origin")
            logger.info("Git remote origin removed")
        self._remote_configured = False

    async def push_to_remote(self) -> bool:
        """Push the local branch to the configured remote branch. Returns success."""
        refspec = f"{self._local_ref}:refs/heads/{self.remote_branch}"
        logger.info(f"Pushing {refspec} to origin")
        code, out = await self._run("push", "origin", refspec)
        if code != 0:
            logger.warning(f"git push to remote failed: {out}")
            return False
        logger.info("Pushed to external remote")
        return True

    async def pull_from_remote(self) -> str:
        """Fetch + fast-forward merge from external remote.

        If the local repo has no commits yet (fresh init), the remote branch
        is adopted directly via ``git reset``.  Otherwise a fast-forward
        merge is attempted.

        Returns a summary string. Raises ``RuntimeError`` on merge conflict
        or fetch failure.
        """
        logger.info(f"Fetching from origin/{self.remote_branch}")
        code, out = await self._run("fetch", "origin", f"refs/heads/{self.remote_branch}")
        if code != 0:
            raise RuntimeError(f"git fetch failed: {out}")

        # Check whether the remote branch actually has any commits.
        code, _ = await self._run("rev-parse", "--verify", self._upstream_ref)
        if code != 0:
            logger.info("Remote branch has no commits yet — nothing to pull")
            return "Remote branch is empty."

        # Not the fetch: an upstream that answers slowly must not hold up the server's commits and sandbox pushes.
        async with self.lock:
            return await self._take_upstream()

    async def _take_upstream(self) -> str:
        """Adopt or fast-forward to the fetched upstream branch; returns the summary for ``pull_from_remote``."""
        if not await self.has_commits():
            # Empty local repo — adopt the remote branch wholesale.
            logger.info(f"Local repo is empty, resetting to origin/{self.remote_branch}")
            code, out = await self._run("reset", "--hard", self._upstream_ref)
            if code != 0:
                raise RuntimeError(f"git reset to origin/{self.remote_branch} failed: {out}")
            code, short = await self._run("rev-parse", "--short", "HEAD")
            tip = short.strip() if code == 0 else "?"
            code, subjects = await self._run("log", "-10", "--format=%s")
            lead = f"Loaded the remote knowledge branch into this workspace. Your copy is now at revision {tip}."
            if code == 0 and subjects.strip():
                bullets = _log_subjects_as_bullets(subjects)
                return f"{lead}\n\nLatest commits on that branch (newest first):\n{bullets}"
            return lead

        logger.info("Merging from remote")
        code, head_before = await self._run("rev-parse", "HEAD")
        if code != 0:
            raise RuntimeError(f"git rev-parse HEAD failed: {head_before}")
        head_before = head_before.strip()
        code, out = await self._run("merge", "--allow-unrelated-histories", "--no-edit", self._upstream_ref)
        if code != 0:
            raise RuntimeError(
                f"Merge conflict in knowledge repo. Resolve manually in {self.repo_dir} and restart.\n{out}"
            )

        code, head_after = await self._run("rev-parse", "HEAD")
        if code != 0:
            raise RuntimeError(f"git rev-parse HEAD failed after merge: {head_after}")
        head_after = head_after.strip()
        if head_before == head_after:
            return "Already up to date."

        code_s, short = await self._run("rev-parse", "--short", "HEAD")
        tip = short.strip() if code_s == 0 else head_after[:7]
        code_n, n_out = await self._run("rev-list", "--count", f"{head_before}..{head_after}")
        n = int(n_out.strip()) if code_n == 0 and n_out.strip().isdigit() else 0
        if n == 1:
            lead = "Pulled 1 new commit from the remote."
        elif n > 1:
            lead = f"Pulled {n} new commits from the remote."
        else:
            lead = "Pulled updates from the remote."

        code, subjects = await self._run(
            "log",
            "--reverse",
            "--format=%s",
            f"{head_before}..{head_after}",
        )
        tail = f"Your knowledge repo is now at revision {tip}."
        if code != 0 or not subjects.strip():
            return f"{lead} {tail}"
        bullets = _log_subjects_as_bullets(subjects)
        return f"{lead} {tail}\n\nWhat changed:\n{bullets}"

    async def remote_status(self) -> tuple[int, int]:
        """Fetch the remote and return ``(ahead, behind)`` for local vs remote.

        ``ahead`` = local commits not on the remote branch; ``behind`` = remote
        commits not in the local branch. Returns ``(0, 0)`` when no remote is
        configured, the remote branch is empty, or the local repo has no commits.
        """
        if not self._remote_configured:
            return 0, 0

        code, _ = await self._run("fetch", "origin", f"refs/heads/{self.remote_branch}")
        if code != 0:
            raise RuntimeError("git fetch from origin failed")

        code, _ = await self._run("rev-parse", "--verify", self._upstream_ref)
        if code != 0:
            # Remote branch has no commits yet — everything local is "ahead".
            if not await self.has_commits():
                return 0, 0
            code_a, a_out = await self._run("rev-list", "--count", "HEAD")
            ahead = int(a_out.strip()) if code_a == 0 and a_out.strip().isdigit() else 0
            return ahead, 0

        if not await self.has_commits():
            code_b, b_out = await self._run("rev-list", "--count", self._upstream_ref)
            behind = int(b_out.strip()) if code_b == 0 and b_out.strip().isdigit() else 0
            return 0, behind

        code, out = await self._run(
            "rev-list",
            "--left-right",
            "--count",
            f"{self._local_ref}...{self._upstream_ref}",
        )
        if code != 0:
            raise RuntimeError(f"git rev-list failed: {out}")
        parts = out.split()
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
            return 0, 0
        return int(parts[0]), int(parts[1])

    async def has_remote(self) -> bool:
        """Check if an ``origin`` remote is configured."""
        code, _ = await self._run("remote", "get-url", "origin")
        return code == 0

    async def has_commits(self) -> bool:
        """Check if the repo has any commits."""
        code, _ = await self._run("rev-parse", "HEAD")
        return code == 0

    async def head_sha(self) -> str | None:
        """Return the full object ID of HEAD, or ``None`` if there are no commits."""
        code, out = await self._run("rev-parse", "HEAD")
        revision = out.strip()
        return revision if code == 0 and re.fullmatch(r"[0-9a-f]{40,64}", revision) else None

    async def head_revision(self) -> tuple[str, str] | None:
        """Return ``(short_hash, subject)`` of HEAD, or ``None`` if there are no commits."""
        code, out = await self._run("log", "-1", "--format=%h%x00%s")
        if code != 0 or not out:
            return None
        short, _, subject = out.partition("\0")
        return short.strip(), subject.strip()

    async def last_commits(self, relative_dir: str, *, limit: int = 2000) -> dict[str, FileCommit]:
        """Map each immediate child of *relative_dir* to the newest commit touching it.

        One ``git log`` walk for the whole directory rather than a process per entry.
        Paths are reported relative to the repo root, so each is folded back to the
        child of *relative_dir* that contains it — that is what a directory row shows.

        ponytail: only the newest *limit* commits touching the directory are walked, so
        a file untouched for longer reports nothing and the row falls back to its mtime.
        The cap bounds the cost on a large history (~0.1s for a 1k-commit walk); stream
        the walk with an early exit once every entry is covered if that stops being
        enough.
        """
        prefix = f"{relative_dir.strip('/')}/" if relative_dir.strip("/") else ""
        args = [
            "log",
            f"-n{limit}",
            "-z",
            f"--format={_LOG_RECORD_SEP}%H%x00%h%x00%ct%x00%s",
            "--name-only",
            "HEAD",
        ]
        if prefix:
            args += ["--", prefix.rstrip("/")]
        code, out = await self._run(*args)
        if code != 0 or not out:
            return {}
        return _parse_last_commits(out, prefix)

    async def session_artifact_changes(self, session_id: str) -> list[SessionArtifactChange]:
        """The artifacts whose ``index.html`` this session's commits touched, most recently changed first.

        One ``git log`` walk, live on every call. ``--grep`` only narrows the walk; the trailer
        itself decides, so a session ID that prefixes another one doesn't match it.
        """
        code, out = await self._run(
            "-c",
            "core.quotePath=false",
            "log",
            "--no-renames",
            "--name-status",
            "--fixed-strings",
            f"--grep=carapace-session: {session_id}",
            "--format=%x01%ct %(trailers:key=carapace-session,valueonly,separator=%x20)",
            "--",
            "artifacts",
        )
        if code != 0:
            if "does not have any commits yet" in out:
                return []
            raise RuntimeError(f"git session artifact changes failed: {out}")
        changes: dict[str, SessionArtifactChange] = {}
        for record in out.split("\x01")[1:]:
            header, *files = record.splitlines()
            timestamp, *sessions = header.split()
            if session_id not in sessions:
                continue
            for line in files:
                status, _, path = line.partition("\t")
                if not (match := _ARTIFACT_INDEX.fullmatch(path)):
                    continue
                slug = match[1]
                # Newest commit first: the first one seen sets last_changed.
                change = changes.setdefault(
                    slug,
                    SessionArtifactChange(
                        slug=slug, created=False, last_changed=datetime.fromtimestamp(int(timestamp), tz=UTC)
                    ),
                )
                change.created |= status == "A"
        return list(changes.values())

    async def session_history(self, relative_path: str) -> tuple[str, str] | None:
        """Return the oldest and newest session trailers touching the current path."""
        code, out = await self._run(
            "--literal-pathspecs",
            "log",
            "--format=%(trailers:key=carapace-session,valueonly)",
            "--",
            relative_path,
        )
        if code != 0:
            if "does not have any commits yet" in out:
                return None
            raise RuntimeError(f"git session history failed: {out}")
        sessions = [line.strip() for line in out.splitlines() if line.strip()]
        return (sessions[-1], sessions[0]) if sessions else None

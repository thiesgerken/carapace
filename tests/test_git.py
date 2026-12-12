"""Tests for GitStore and GitHttpHandler."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import gc
import gzip
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlsplit

import pytest
import uvicorn

import carapace.server as srv
from carapace.builder.skills_head import object_id
from carapace.git import pre_receive
from carapace.git.http import _PUSH_GIT_OPTIONS, GitHttpHandler, GitPrincipal
from carapace.git.store import GitStore, _parse_last_commits

# ── Helpers ──────────────────────────────────────────────────────────


def _has_git() -> bool:
    """Return True if git CLI is available."""
    return os.system("git --version >/dev/null 2>&1") == 0


async def _stream(*chunks: bytes) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield chunk


needs_git = pytest.mark.skipif(not _has_git(), reason="git not available")


class _WatchedLock(asyncio.Lock):
    """A lock that tells when someone has to wait for it."""

    def __init__(self) -> None:
        super().__init__()
        self.contended = asyncio.Event()

    async def acquire(self) -> Literal[True]:
        if self.locked():
            self.contended.set()
        return await super().acquire()


# ── GitStore ─────────────────────────────────────────────────────────


class TestGitStoreParseAuthor:
    """_parse_author template substitution."""

    def test_default_template(self):
        store = GitStore(Path("/tmp"))
        name, email = store._parse_author("sess-123")
        import socket

        expected_host = socket.gethostname()
        assert name == "carapace"
        assert email == f"carapace@{expected_host}"

    def test_custom_template(self):
        store = GitStore(Path("/tmp"), author="Bot <%s@example.com>")
        name, email = store._parse_author("abc")
        assert name == "Bot"
        assert email == "abc@example.com"

    def test_no_angle_brackets(self):
        store = GitStore(Path("/tmp"), author="plain-%s")
        name, email = store._parse_author("sid")
        assert name == "plain-sid"
        assert email == "sid@carapace"

    def test_server_default(self):
        store = GitStore(Path("/tmp"))
        name, email = store._parse_author("server")
        import socket

        expected_host = socket.gethostname()
        assert name == "carapace"
        assert email == f"carapace@{expected_host}"

    def test_hostname_placeholder(self):
        store = GitStore(Path("/tmp"), author="Agent <%s@%h>")
        name, email = store._parse_author("sess-1")
        import socket

        assert name == "Agent"
        assert email == f"sess-1@{socket.gethostname()}"


@needs_git
class TestGitStoreEnsureRepo:
    """ensure_repo creates a valid Git repo with the pre-receive hook."""

    @pytest.fixture
    def repo_dir(self, tmp_path: Path) -> Path:
        return tmp_path / "knowledge"

    async def test_creates_repo(self, repo_dir: Path):
        store = GitStore(repo_dir, remote_branch="main")
        await store.ensure_repo()

        assert (repo_dir / ".git").is_dir()
        assert (repo_dir / ".git" / "hooks" / "pre-receive").exists()

    async def test_hook_is_executable(self, repo_dir: Path):
        store = GitStore(repo_dir)
        await store.ensure_repo()

        hook = repo_dir / ".git" / "hooks" / "pre-receive"
        mode = hook.stat().st_mode
        assert mode & stat.S_IXUSR

    async def test_idempotent(self, repo_dir: Path):
        store = GitStore(repo_dir)
        await store.ensure_repo()
        await store.ensure_repo()  # second call should not fail

        assert (repo_dir / ".git").is_dir()

    async def test_update_instead_configured(self, repo_dir: Path):
        store = GitStore(repo_dir)
        await store.ensure_repo()

        _, out = await store._run("config", "receive.denyCurrentBranch")
        assert out == "updateInstead"

    async def test_limits_what_a_push_may_take_also_in_an_existing_repo(self, repo_dir: Path):
        store = GitStore(repo_dir)
        await store.ensure_repo()
        await store._run("config", "receive.maxInputSize", "1g")
        await store.ensure_repo()

        limits = {}
        for key in ("receive.maxInputSize", "receive.unpackLimit"):
            _, limits[key] = await store._run("config", key)
        assert limits == {"receive.maxInputSize": "50m", "receive.unpackLimit": "1"}

    async def test_replace_refs_are_ignored(self, repo_dir: Path):
        store = GitStore(repo_dir)
        await store.ensure_repo()
        for content in ("shown", "real"):
            (repo_dir / "note.md").write_text(content)
            await store.commit(lambda: ["note.md"], content)
        await store._run("replace", "HEAD", "HEAD~1")

        _, out = await store._run("show", "HEAD:note.md")
        assert out == "real"


@dataclass
class SentinelStub:
    server: asyncio.Server
    requests: list[dict[str, Any]]
    responses: list[tuple[int, bytes]]
    # Knows the pushes under review when they come over HTTP.
    handler: GitHttpHandler | None = None
    # Cleared to let a review wait, as for the user.
    may_answer: asyncio.Event = field(default_factory=asyncio.Event)
    review_started: asyncio.Event = field(default_factory=asyncio.Event)


@pytest.fixture
async def sentinel_api() -> AsyncIterator[SentinelStub]:
    async def review(request: dict[str, Any]) -> tuple[int, bytes]:
        stub.requests.append(request)
        response = stub.responses.pop(0)
        stub.review_started.set()
        await stub.may_answer.wait()
        return response

    async def respond(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        headers = (await reader.readuntil(b"\r\n\r\n")).decode()
        length = next(
            int(line.split(":", 1)[1]) for line in headers.split("\r\n") if line.lower().startswith("content-length:")
        )
        request = json.loads(await reader.readexactly(length))
        if stub.handler is None:
            status, body = await review(request)
        else:
            async with stub.handler.review(request["push_id"], last_ref=request["is_last_ref"]) as push:
                status, body = await review(request)
                push.approved = json.loads(body)["verdict"] == "allow"
        writer.write(f"HTTP/1.1 {status} Response\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
        stub = SentinelStub(server, [], [(200, b'{"verdict": "allow"}')])
        stub.may_answer.set()
        yield stub


@needs_git
class TestPreReceiveHook:
    @pytest.fixture
    async def sender(self, tmp_path: Path) -> GitStore:
        receiver = GitStore(tmp_path / "receiver")
        await receiver.ensure_repo()
        (receiver.repo_dir / "note.md").write_text("initial\n")
        await receiver.commit(lambda: ["note.md"], "initial")
        sender = GitStore(tmp_path / "sender")
        await sender._run("clone", str(receiver.repo_dir), str(sender.repo_dir), cwd=tmp_path)
        await sender._run("config", "user.name", "Test")
        await sender._run("config", "user.email", "test@example.com")
        (sender.repo_dir / "note.md").write_text('incoming "quoted" content\n')
        await sender.commit(lambda: ["note.md"], "incoming change")
        return sender

    @pytest.fixture
    def hook_env(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        sentinel_api: SentinelStub,
    ) -> None:
        monkeypatch.setenv("CARAPACE_PUSH_ID", "push-test")
        monkeypatch.setenv("CARAPACE_SESSION_ID", "session-test")
        monkeypatch.setenv("CARAPACE_DEFAULT_BRANCH", "main")
        monkeypatch.setenv("CARAPACE_API_PORT", str(sentinel_api.server.sockets[0].getsockname()[1]))
        # The runtime image exposes Git, but no shell, jq, or curl on PATH.
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        git = shutil.which("git")
        assert git is not None
        (bin_dir / "git").symlink_to(git)
        monkeypatch.setenv("PATH", str(bin_dir))

    @pytest.mark.parametrize("branch", ["main", "feature"])
    async def test_push_evaluates_diff_without_shell_tools(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
        branch: str,
    ) -> None:
        code, output = await sender._run("push", "origin", f"HEAD:refs/heads/{branch}")

        assert code == 0, output
        [payload] = sentinel_api.requests
        assert payload["session_id"] == "session-test"
        assert payload["ref"] == f"refs/heads/{branch}"
        assert payload["is_default_branch"] is (branch == "main")
        assert "incoming change" in payload["change"]["commits"]
        assert "initial" not in payload["change"]["commits"]
        assert '+incoming "quoted" content' in payload["change"]["diff"]
        assert "-initial" in payload["change"]["diff"]
        assert payload["change"]["flake_locks"] == []
        receiver = GitStore(sender.repo_dir.parent / "receiver")
        _, pushed_sha = await receiver._run("rev-parse", f"refs/heads/{branch}")
        assert pushed_sha == await sender.head_sha()

    async def test_new_branch_is_reviewed_from_its_fork_point(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        receiver = GitStore(sender.repo_dir.parent / "receiver")
        (receiver.repo_dir / "later.md").write_text("another session\n")
        await receiver.commit(lambda: ["later.md"], "default branch moved on")

        code, output = await sender._run("push", "origin", "HEAD:refs/heads/feature")

        assert code == 0, output
        [payload] = sentinel_api.requests
        assert "later.md" not in payload["change"]["diff"]
        assert '+incoming "quoted" content' in payload["change"]["diff"]

    async def test_new_branch_without_shared_history_is_reviewed_whole(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        await sender._run("checkout", "--orphan", "unrelated")
        await sender.commit(lambda: ["note.md"], "unrelated root")

        code, output = await sender._run("push", "origin", "HEAD:refs/heads/unrelated")

        assert code == 0, output
        [payload] = sentinel_api.requests
        assert "unrelated root" in payload["change"]["commits"]
        assert '+incoming "quoted" content' in payload["change"]["diff"]
        assert "-initial" not in payload["change"]["diff"]

    async def test_push_sends_both_sides_of_each_changed_flake_lock(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        lock = sender.repo_dir / "skills" / "demo" / "flake.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text('{"version": 7}\n')
        await sender.commit(lambda: ["skills/demo/flake.lock"], "add lock")
        assert (await sender._run("push", "origin", "HEAD:refs/heads/main"))[0] == 0
        lock.write_text('{"version": 7, "changed": true}\n')
        await sender.commit(lambda: ["skills/demo/flake.lock"], "bump lock")
        sentinel_api.responses.append((200, b'{"verdict": "allow"}'))
        assert (await sender._run("push", "origin", "HEAD:refs/heads/main"))[0] == 0

        added, bumped = (payload["change"]["flake_locks"] for payload in sentinel_api.requests)
        assert added == [{"path": "skills/demo/flake.lock", "old": None, "new": '{"version": 7}\n'}]
        assert bumped == [
            {
                "path": "skills/demo/flake.lock",
                "old": '{"version": 7}\n',
                "new": '{"version": 7, "changed": true}\n',
            }
        ]

    async def test_new_branch_sends_the_flake_lock_of_its_fork_point(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        lock = sender.repo_dir / "flake.lock"
        lock.write_text('{"version": 7}\n')
        await sender.commit(lambda: ["flake.lock"], "add lock")
        assert (await sender._run("push", "origin", "HEAD:refs/heads/main"))[0] == 0
        lock.write_text('{"version": 7, "changed": true}\n')
        await sender.commit(lambda: ["flake.lock"], "bump lock")
        sentinel_api.responses.append((200, b'{"verdict": "allow"}'))
        assert (await sender._run("push", "origin", "HEAD:refs/heads/feature"))[0] == 0

        assert sentinel_api.requests[1]["change"]["flake_locks"] == [
            {"path": "flake.lock", "old": '{"version": 7}\n', "new": '{"version": 7, "changed": true}\n'}
        ]

    async def test_oversized_artifact_rejected_before_sentinel(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        artifact = sender.repo_dir / "artifacts" / "oversized"
        artifact.mkdir(parents=True)
        (artifact / "index.html").write_bytes(b"x" * (5 * 1024 * 1024))
        (artifact / "data.bin").write_bytes(b"x" * (5 * 1024 * 1024 + 1))
        await sender.commit(lambda: ["artifacts/oversized"], "add oversized artifact")
        receiver = GitStore(sender.repo_dir.parent / "receiver")
        before = await receiver.head_sha()

        code, output = await sender._run("push", "origin", "HEAD:main")

        assert code != 0, output
        assert "DENIED: artifact oversized exceeds the 10 MiB directory limit" in output
        assert sentinel_api.requests == []
        assert await receiver.head_sha() == before

    async def _push_change(self, sender: GitStore, sentinel_api: SentinelStub, *new_paths: str) -> dict[str, Any]:
        """What the hook sends for a push that adds *new_paths*, which need not fit a file system."""
        _, blob = await sender._run("rev-parse", "HEAD:note.md")
        entries = b"".join(f"100644 {blob}\t{path}\0".encode() for path in new_paths)
        subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=sender.repo_dir, input=entries, check=True)
        await sender._run("commit", "-q", "-m", "add paths")
        code, output = await sender._run("push", "origin", "HEAD:refs/heads/feature")
        assert code == 0, output
        [payload] = sentinel_api.requests
        return payload["change"]

    async def test_push_names_every_touched_path(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        files = {
            "artifacts/removed/index.html": b"gone\n",
            "notes/report.html": b"one\ntwo\nthree\n",
            "artifacts/moved/index.html": b"four\nfive\nsix\n",
        }
        for name, content in files.items():
            (sender.repo_dir / name).parent.mkdir(parents=True, exist_ok=True)
            (sender.repo_dir / name).write_bytes(content)
        await sender.commit(lambda: list(files), "base")
        assert (await sender._run("push", "origin", "HEAD:main"))[0] == 0
        sentinel_api.requests.clear()
        sentinel_api.responses.append((200, b'{"verdict": "allow"}'))

        await sender._run("rm", "-q", "artifacts/removed/index.html")
        (sender.repo_dir / "artifacts" / "report").mkdir()
        await sender._run("mv", "notes/report.html", "artifacts/report/index.html")
        await sender._run("mv", "artifacts/moved/index.html", "notes.html")
        odd = sender.repo_dir / "artifacts" / "über uns" / 'a\n"b"\t.png'
        odd.parent.mkdir()
        odd.write_bytes(b"\0\1")
        await sender._run("add", "artifacts")
        await sender._run("commit", "-m", "touch artifacts")
        code, output = await sender._run("push", "origin", "HEAD:main")

        assert code == 0, output
        [payload] = sentinel_api.requests
        assert {(path["path"], path["added"], path["removed"]) for path in payload["change"]["paths"]} == {
            ("artifacts/moved/index.html", 0, 3),
            ("artifacts/removed/index.html", 0, 1),
            ("artifacts/report/index.html", 3, 0),
            ('artifacts/über uns/a\n"b"\t.png', None, None),
            ("notes.html", 3, 0),
            ("notes/report.html", 0, 3),
        }
        assert payload["change"]["artifacts"] == ["moved", "removed", "report", "über uns"]
        assert payload["change"]["paths_left_out"] == []

    async def test_push_says_how_much_of_a_large_change_it_left_out(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        (sender.repo_dir / "note.md").write_text("line\rwith a carriage return\n" + "ü" * 5_000_000 + "\n")
        await sender.commit(lambda: ["note.md"], "large change")
        for number in range(3):
            await sender._run("commit", "--allow-empty", "-m", f"{number} " + "x" * 5000)

        change = await self._push_change(sender, sentinel_api, "z.md")

        assert len(change["diff"]) == 8192
        assert "+line\rwith a carriage return\n+üüü" in change["diff"]
        assert change["diff_truncated"] is True
        assert {path["path"] for path in change["paths"]} == {"note.md", "z.md"}
        # Newest first: "add paths" and "2 xxx" fit, "1 xxx" is cut.
        assert len(change["commits"]) == 8192
        assert change["commits"].count("\n") == 2
        assert change["commits_left_out"] == 4

    async def test_small_push_leaves_nothing_out(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        change = await self._push_change(sender, sentinel_api, "z.md")

        assert change["diff_truncated"] is False
        assert change["commits_left_out"] == 0
        assert change["paths_left_out"] == []
        assert (change["skipped_flake_locks"], change["more_skipped_flake_locks"]) == ([], 0)

    async def test_gitmodules_cannot_hide_a_submodule_change(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        async def commit_submodule_at(sha: str | None) -> None:
            await sender._run("update-index", "--add", "--cacheinfo", f"160000,{sha},sub")
            await sender._run("commit", "-m", "submodule")

        (sender.repo_dir / ".gitmodules").write_text('[submodule "sub"]\npath = sub\nurl = x\nignore = all\n')
        await sender.commit(lambda: [".gitmodules"], "hide submodule changes")
        await commit_submodule_at(await sender.head_sha())
        assert (await sender._run("push", "origin", "HEAD:main"))[0] == 0
        sentinel_api.requests.clear()
        sentinel_api.responses.append((200, b'{"verdict": "allow"}'))
        new_sha = await sender.head_sha()
        await commit_submodule_at(new_sha)

        code, output = await sender._run("push", "origin", "HEAD:main")

        assert code == 0, output
        [payload] = sentinel_api.requests
        assert [path["path"] for path in payload["change"]["paths"]] == ["sub"]
        assert f"+Subproject commit {new_sha}" in payload["change"]["diff"]

    async def test_many_paths_in_one_directory_do_not_push_out_the_others(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        change = await self._push_change(
            sender,
            sentinel_api,
            *(f"artifacts/report/{n:04}.png" for n in range(3000)),
            "USER.md",
            "skills/x/SKILL.md",
        )

        listed = [path["path"] for path in change["paths"]]
        assert {"USER.md", "note.md", "skills/x/SKILL.md"} < set(listed)
        assert listed == sorted(listed)
        # The large directory gets what the others leave of the list.
        artifacts = [path for path in listed if path.startswith("artifacts/")]
        assert 15_000 < sum(len(json.dumps(path)) for path in listed) <= 16 * 1024
        assert change["paths_left_out"] == [{"directory": "artifacts", "count": 3000 - len(artifacts)}]

    async def test_an_artifact_that_is_not_listed_is_still_named(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        change = await self._push_change(
            sender, sentinel_api, *(f"artifacts/a/{n:04}.png" for n in range(3000)), "artifacts/report/index.html"
        )

        assert change["artifacts"] == ["a", "report"]
        assert "artifacts/report/index.html" not in {path["path"] for path in change["paths"]}

    async def test_directories_beyond_the_ones_told_apart_are_counted_together(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        change = await self._push_change(
            sender, sentinel_api, *(f"{d:02}/{'x' * 100}{n:03}.md" for d in range(30) for n in range(100))
        )

        # 20 directories are told apart; note.md at the top level comes after them.
        assert {left_out["directory"] for left_out in change["paths_left_out"]} == {
            None,
            *(f"{d:02}" for d in range(20)),
        }
        assert sum(left_out["count"] for left_out in change["paths_left_out"]) + len(change["paths"]) == 3001

    async def test_too_many_artifacts_are_not_listed_at_all(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        change = await self._push_change(sender, sentinel_api, *(f"artifacts/{n}/index.html" for n in range(1001)))

        assert change["artifacts"] is None

    async def test_flake_locks_that_are_too_large_or_too_many_are_named_or_counted(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        (sender.repo_dir / "flake.lock").write_bytes(b" " * (2 * 1024 * 1024 + 1))
        await sender.commit(lambda: ["flake.lock"], "padded lock")

        change = await self._push_change(sender, sentinel_api, *(f"skills/{n:03}/flake.lock" for n in range(300)))

        # flake.lock is over the size limit; the locks after the first 50 others are over the count.
        assert [lock["path"] for lock in change["flake_locks"]] == [f"skills/{n:03}/flake.lock" for n in range(50)]
        skipped = change["skipped_flake_locks"]
        assert skipped[:2] == ["flake.lock", "skills/050/flake.lock"]
        assert len(json.dumps(skipped)) < 5000
        assert 50 + len(skipped) + change["more_skipped_flake_locks"] == 301

    async def test_a_path_no_file_system_takes_is_denied(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        with pytest.raises(AssertionError, match="DENIED: the push contains a path longer than 4 KiB"):
            await self._push_change(sender, sentinel_api, "/".join(["d" * 200] * 25))

        assert sentinel_api.requests == []

    def test_a_failing_git_is_not_taken_for_a_small_change(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)

        with pytest.raises(subprocess.CalledProcessError):
            pre_receive._head(8192, "diff", "0" * 40, "1" * 40)
        with pytest.raises(subprocess.CalledProcessError):
            list(pre_receive._records("ls-tree", "-z", "HEAD"))

    @pytest.mark.parametrize(
        ("status", "body"),
        [
            (200, b'{"verdict": "deny", "reason": "protected file"}'),
            (200, b'{"verdict": "unknown", "reason": "invalid verdict"}'),
            (200, b"invalid json"),
            (302, b'{"verdict": "allow"}'),
            (503, b'{"verdict": "allow"}'),
        ],
    )
    async def test_push_fails_closed(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
        status: int,
        body: bytes,
    ) -> None:
        sentinel_api.responses[:] = [(status, body)]
        receiver = GitStore(sender.repo_dir.parent / "receiver")
        before = await receiver.head_sha()

        code, output = await sender._run("push", "origin", "HEAD:main")

        assert code != 0
        assert "pre-receive hook declined" in output
        assert await receiver.head_sha() == before

    async def test_only_the_review_of_the_last_ref_says_so(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        sentinel_api.responses.append((200, b'{"verdict": "allow"}'))

        code, output = await sender._run("push", "origin", "HEAD:feature-a", "HEAD:feature-b")

        assert code == 0, output
        assert [payload["is_last_ref"] for payload in sentinel_api.requests] == [False, True]

    async def test_denied_ref_rejects_entire_push(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        sentinel_api.responses.append((200, b'{"verdict": "deny", "reason": "protected file"}'))
        receiver = GitStore(sender.repo_dir.parent / "receiver")
        before = await receiver.head_sha()

        code, output = await sender._run("push", "origin", "HEAD:feature-a", "HEAD:feature-b")

        assert code != 0
        assert "protected file" in output
        assert [payload["ref"] for payload in sentinel_api.requests] == ["refs/heads/feature-a", "refs/heads/feature-b"]
        _, branches = await receiver._run("for-each-ref", "--format=%(refname)", "refs/heads/")
        assert branches == "refs/heads/main"
        assert await receiver.head_sha() == before

    async def test_unreachable_sentinel_rejects_push(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        sentinel_api.server.close()
        await sentinel_api.server.wait_closed()

        code, output = await sender._run("push", "origin", "HEAD:main")

        assert code != 0
        assert "DENIED: failed to reach sentinel API" in output

    @pytest.mark.parametrize("namespace", ["refs/replace", "refs/remotes/origin", "refs/notes"])
    async def test_only_branches_and_tags_are_accepted(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
        namespace: str,
    ) -> None:
        ref = f"{namespace}/{await sender.head_sha()}"

        code, output = await sender._run("push", "origin", f"HEAD:{ref}")

        assert code != 0
        assert f"DENIED: {ref} is neither a branch nor a tag" in output
        assert sentinel_api.requests == []
        receiver = GitStore(sender.repo_dir.parent / "receiver")
        assert (await receiver._run("rev-parse", "--verify", ref))[0] != 0

    @pytest.mark.parametrize(
        "ref",
        [
            *(f"{kind}/{name}" for kind in ("heads", "tags") for name in ("HEAD", "Origin/main", "refs/heads/main")),
            "heads/MAIN",
            "tags/main",
            "tags/ref\u017f/heads/main",
        ],
    )
    async def test_reserved_names_are_refused(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
        ref: str,
    ) -> None:
        # Next to a loose `main`, Git itself refuses `MAIN` on a file system that ignores case.
        receiver = GitStore(sender.repo_dir.parent / "receiver")
        assert (await receiver._run("pack-refs", "--all"))[0] == 0

        code, output = await sender._run("push", "origin", f"HEAD:refs/{ref}")

        assert code != 0
        assert f"DENIED: the name {ref.split('/', 1)[1]} is reserved" in output
        assert sentinel_api.requests == []

    async def test_control_characters_in_a_commit_subject_are_replaced(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        subject = "\N{WOMAN}\u200d\N{PERSONAL COMPUTER} für\rRef: refs/heads/other\u2028\x1b[2K\u202eend"
        _, sha = await sender._run("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", subject)

        code, output = await sender._run("push", "origin", f"{sha}:refs/heads/main")

        assert code == 0, output
        [payload] = sentinel_api.requests
        shown = subject
        for control in ("\r", "\u2028", "\x1b", "\u202e"):
            shown = shown.replace(control, "\ufffd")
        assert str(payload["change"]["commits"]).splitlines()[0].endswith(f" {shown}")
        assert payload["change"]["commits_left_out"] == 0

    @pytest.mark.skipif(sys.platform != "linux", reason="only Linux enforces the limit")
    async def test_commits_that_add_up_beyond_the_memory_limit_are_refused(
        self,
        sender: GitStore,
        hook_env: None,
        sentinel_api: SentinelStub,
    ) -> None:
        message = sender.repo_dir / "message"
        message.write_text("x" * 60 * 1024 * 1024)
        sha = "HEAD"
        for _ in range(6):
            _, sha = await sender._run("commit-tree", "HEAD^{tree}", "-p", sha, "-F", str(message))

        code, output = await sender._run("push", "origin", f"{sha}:refs/heads/feature")

        assert code != 0
        assert "Out of memory" in output
        assert sentinel_api.requests == []

    async def test_tag_is_reviewed(self, sender: GitStore, hook_env: None, sentinel_api: SentinelStub) -> None:
        code, output = await sender._run("push", "origin", "HEAD:refs/tags/v1")

        assert code == 0, output
        [payload] = sentinel_api.requests
        assert payload["ref"] == "refs/tags/v1"

    async def test_empty_input_is_denied(self, sender: GitStore, hook_env: None) -> None:
        hook = sender.repo_dir.parent / "receiver" / ".git" / "hooks" / "pre-receive"
        proc = await asyncio.create_subprocess_exec(
            str(hook), stdin=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        _, stderr = await proc.communicate()

        assert proc.returncode != 0
        assert b"DENIED: no refs received for evaluation" in stderr


@needs_git
class TestGitStoreHeadRevision:
    @pytest.fixture
    async def store(self, tmp_path: Path) -> GitStore:
        s = GitStore(tmp_path / "knowledge", remote_branch="main")
        await s.ensure_repo()
        return s

    async def test_none_without_commits(self, store: GitStore):
        assert await store.head_sha() is None
        assert await store.head_revision() is None

    async def test_returns_short_hash_and_subject(self, store: GitStore):
        (store.repo_dir / "test.md").write_text("hello")
        await store.commit(lambda: ["test.md"], "add test file")

        revision = await store.head_revision()

        assert revision is not None
        short, subject = revision
        assert subject == "add test file"
        _, full = await store._run("rev-parse", "HEAD")
        assert await store.head_sha() == full
        assert full.startswith(short)

    async def test_subject_with_null_safe_characters(self, store: GitStore):
        (store.repo_dir / "test.md").write_text("hello")
        await store.commit(lambda: ["test.md"], "\U0001f4be session: add 2026-06-01-21-07-0062199d")

        revision = await store.head_revision()

        assert revision is not None
        assert revision[1] == "\U0001f4be session: add 2026-06-01-21-07-0062199d"


@needs_git
class TestGitStoreCommit:
    @pytest.fixture
    async def store(self, tmp_path: Path) -> GitStore:
        repo = tmp_path / "knowledge"
        s = GitStore(repo, remote_branch="main")
        await s.ensure_repo()
        return s

    async def test_commit_new_file(self, store: GitStore):
        (store.repo_dir / "test.md").write_text("hello")
        result = await store.commit(lambda: ["test.md"], "add test file")
        assert result is True

    async def test_commit_returning_sha(self, store: GitStore):
        (store.repo_dir / "test.md").write_text("hello")
        sha = await store.commit_returning_sha(lambda: ["test.md"], "add test file")
        assert sha is not None
        assert sha == await store.head_sha()
        assert await store.commit_returning_sha(lambda: ["test.md"], "unchanged") is None

    async def test_repack_leaves_one_pack_with_a_bitmap(self, store: GitStore):
        note = store.repo_dir / "note.md"
        note.write_text("one")
        await store.commit(lambda: ["note.md"], "first")
        await store.repack()
        note.write_text("two")
        await store.commit(lambda: ["note.md"], "second")

        await store.repack()

        packs = store.repo_dir / ".git" / "objects" / "pack"
        assert len(list(packs.glob("*.pack"))) == 1
        assert len(list(packs.glob("*.bitmap"))) == 1
        _, counts = await store._run("count-objects", "-v")
        assert "count: 0" in counts.splitlines()

    async def test_repack_skips_a_repo_whose_refs_did_not_move(self, store: GitStore):
        (store.repo_dir / "note.md").write_text("one")
        await store.commit(lambda: ["note.md"], "first")
        await store.repack()

        with patch.object(store, "_run", wraps=store._run) as run:
            await store.repack()

        assert [call.args[0] for call in run.call_args_list] == ["for-each-ref"]

    async def test_commit_nothing_staged(self, store: GitStore):
        result = await store.commit(lambda: [], "empty commit")
        assert result is False

    async def test_commit_no_changes(self, store: GitStore):
        (store.repo_dir / "test.md").write_text("hello")
        await store.commit(lambda: ["test.md"], "first")
        # Same content, no changes
        result = await store.commit(lambda: ["test.md"], "second")
        assert result is False

    async def test_commit_does_not_stage_unrelated_deletions(self, store: GitStore):
        tracked = store.repo_dir / "tracked.txt"
        unrelated = store.repo_dir / "unrelated.txt"
        tracked.write_text("one")
        unrelated.write_text("two")
        await store.commit(lambda: ["tracked.txt", "unrelated.txt"], "initial")

        tracked.write_text("updated")
        unrelated.unlink()

        result = await store.commit(lambda: ["tracked.txt"], "update tracked")

        assert result is True
        assert unrelated.exists() is False
        code, _ = await store._run("ls-files", "--error-unmatch", "unrelated.txt")
        assert code == 0

    async def test_commit_stages_a_removal(self, store: GitStore):
        target = store.repo_dir / "gone.txt"
        target.write_text("bye")
        await store.commit(lambda: ["gone.txt"], "initial")

        target.unlink()

        result = await store.commit(lambda: ["gone.txt"], "remove file")

        assert result is True
        code, _ = await store._run("ls-files", "--error-unmatch", "gone.txt")
        assert code != 0

    async def test_a_failed_commit_leaves_nothing_for_the_next_writer(self, store: GitStore):
        (store.repo_dir / "kept.md").write_text("committed\n")
        (store.repo_dir / "gone.md").write_text("committed\n")
        await store.commit(lambda: ["kept.md", "gone.md"], "initial")
        hook = store.repo_dir / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)

        def change() -> list[str]:
            (store.repo_dir / "kept.md").write_text("changed\n")
            (store.repo_dir / "gone.md").unlink()
            (store.repo_dir / "memory" / "week").mkdir(parents=True)
            (store.repo_dir / "memory" / "week" / "w1.md").write_text("new\n")
            return ["kept.md", "gone.md", "memory"]

        with pytest.raises(RuntimeError, match="git commit failed"):
            await store.commit(change, "failed")
        assert await store._run("status", "--short", "--untracked-files=all") == (0, "")

        hook.unlink()
        (store.repo_dir / "note.md").write_text("another writer\n")
        assert await store.commit(lambda: ["note.md"], "other writer")

        assert await store._run("show", "--format=", "--name-only", "HEAD") == (0, "note.md")
        assert await store._run("status", "--short", "--untracked-files=all") == (0, "")

    async def test_commit_does_not_push_when_remote_is_configured(self, store: GitStore):
        (store.repo_dir / "test.md").write_text("hello")
        store.has_remote = AsyncMock(return_value=True)
        store.push_to_remote = AsyncMock()

        result = await store.commit(lambda: ["test.md"], "add test file")

        assert result is True
        store.push_to_remote.assert_not_awaited()

    async def test_has_commits(self, store: GitStore):
        assert not await store.has_commits()
        (store.repo_dir / "f.txt").write_text("x")
        await store.commit(lambda: ["f.txt"], "init")
        assert await store.has_commits()


@needs_git
class TestGitStoreRemote:
    @pytest.fixture
    async def store(self, tmp_path: Path) -> GitStore:
        repo = tmp_path / "knowledge"
        s = GitStore(repo, remote_branch="main")
        await s.ensure_repo()
        return s

    async def test_no_remote_initially(self, store: GitStore):
        assert not await store.has_remote()

    async def test_add_remote(self, store: GitStore):
        await store.add_remote("https://example.com/repo.git")
        assert await store.has_remote()

    async def test_add_remote_with_token(self, store: GitStore):
        await store.add_remote("https://example.com/repo.git", token="tok123")
        assert await store.has_remote()
        _, url = await store._run("remote", "get-url", "origin")
        assert "x-access-token:tok123@" in url

    async def test_update_remote(self, store: GitStore):
        await store.add_remote("https://old.com/repo.git")
        await store.add_remote("https://new.com/repo.git")
        _, url = await store._run("remote", "get-url", "origin")
        assert "new.com" in url

    async def test_remove_remote(self, store: GitStore):
        await store.add_remote("https://example.com/repo.git", token="tok123")
        assert store.remote_configured is True

        await store.remove_remote()

        assert store.remote_configured is False
        assert not await store.has_remote()

    async def test_pull_no_remote_fails(self, store: GitStore):
        with pytest.raises(RuntimeError, match="fetch failed"):
            await store.pull_from_remote()

    async def test_push_no_remote_does_not_raise(self, store: GitStore):
        # push logs a warning but does not raise
        await store.push_to_remote()

    async def test_pull_twice_reports_already_up_to_date_second_time(self, tmp_path: Path) -> None:
        """Second pull with no new remote commits must not repeat the prior log summary."""
        bare = tmp_path / "origin.git"
        bare.mkdir()
        subprocess.run(["git", "init", "--bare", "-b", "main"], cwd=bare, check=True)

        seed = tmp_path / "seed"
        seed.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=seed, check=True)
        subprocess.run(["git", "config", "user.email", "seed@test"], cwd=seed, check=True)
        subprocess.run(["git", "config", "user.name", "seed"], cwd=seed, check=True)
        (seed / "a.txt").write_text("x")
        subprocess.run(["git", "add", "a.txt"], cwd=seed, check=True)
        subprocess.run(["git", "commit", "-m", "seed commit"], cwd=seed, check=True)
        subprocess.run(["git", "remote", "add", "origin", str(bare.resolve())], cwd=seed, check=True)
        subprocess.run(["git", "push", "-u", "origin", "main"], cwd=seed, check=True)

        knowledge = tmp_path / "knowledge"
        store = GitStore(knowledge, remote_branch="main")
        await store.ensure_repo()
        await store.add_remote(str(bare.resolve()))

        first = await store.pull_from_remote()
        assert "revision" in first
        assert "seed commit" in first
        second = await store.pull_from_remote()
        assert second == "Already up to date."


@needs_git
class TestGitStoreRemoteStatus:
    async def _seeded_bare(self, tmp_path: Path) -> Path:
        """Create a bare remote with one commit on main and return its path."""
        bare = tmp_path / "origin.git"
        bare.mkdir()
        subprocess.run(["git", "init", "--bare", "-b", "main"], cwd=bare, check=True)
        seed = tmp_path / "seed"
        seed.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=seed, check=True)
        subprocess.run(["git", "config", "user.email", "seed@test"], cwd=seed, check=True)
        subprocess.run(["git", "config", "user.name", "seed"], cwd=seed, check=True)
        (seed / "a.txt").write_text("x")
        subprocess.run(["git", "add", "a.txt"], cwd=seed, check=True)
        subprocess.run(["git", "commit", "-m", "seed commit"], cwd=seed, check=True)
        subprocess.run(["git", "remote", "add", "origin", str(bare.resolve())], cwd=seed, check=True)
        subprocess.run(["git", "push", "-u", "origin", "main"], cwd=seed, check=True)
        return bare

    async def test_no_remote_returns_zero(self, tmp_path: Path) -> None:
        store = GitStore(tmp_path / "knowledge", remote_branch="main")
        await store.ensure_repo()
        assert await store.remote_status() == (0, 0)

    async def test_in_sync_after_pull(self, tmp_path: Path) -> None:
        bare = await self._seeded_bare(tmp_path)
        store = GitStore(tmp_path / "knowledge", remote_branch="main")
        await store.ensure_repo()
        await store.add_remote(str(bare.resolve()))
        await store.pull_from_remote()
        assert await store.remote_status() == (0, 0)

    async def test_lookalike_branches_and_tags_do_not_change_the_sync(self, tmp_path: Path) -> None:
        bare = await self._seeded_bare(tmp_path)
        repo = tmp_path / "knowledge"
        store = GitStore(repo, remote_branch="main")
        await store.ensure_repo()
        await store.add_remote(str(bare.resolve()))
        await store.pull_from_remote()
        seeded = await store.head_sha()
        assert seeded is not None
        # What a sandbox may push: a commit that is on neither main, under names that shadow the store's refs.
        _, other = await store._run("commit-tree", f"{seeded}^{{tree}}", "-p", seeded, "-m", "lookalike")
        for ref in ("tags/origin/main", "heads/origin/main", "tags/main", "tags/HEAD", "heads/HEAD"):
            assert (await store._run("update-ref", f"refs/{ref}", other))[0] == 0

        assert await store.head_sha() == seeded
        assert await store.pull_from_remote() == "Already up to date."
        assert await store.head_sha() == seeded
        (repo / "local.txt").write_text("y")
        await store.commit(lambda: ["local.txt"], "local change")
        assert await store.remote_status() == (1, 0)
        assert await store.push_to_remote()
        pushed = subprocess.run(["git", "rev-parse", "refs/heads/main"], cwd=bare, check=True, capture_output=True)
        assert pushed.stdout.decode().strip() == await store.head_sha()

    async def test_first_pull_adopts_upstream_despite_a_lookalike(self, tmp_path: Path) -> None:
        bare = await self._seeded_bare(tmp_path)
        store = GitStore(tmp_path / "knowledge", remote_branch="main")
        await store.ensure_repo()
        await store.add_remote(str(bare.resolve()))
        _, tree = await store._run("write-tree")
        _, other = await store._run("commit-tree", tree, "-m", "lookalike")
        assert (await store._run("update-ref", "refs/tags/origin/main", other))[0] == 0

        await store.pull_from_remote()

        upstream = subprocess.run(["git", "rev-parse", "refs/heads/main"], cwd=bare, check=True, capture_output=True)
        assert await store.head_sha() == upstream.stdout.decode().strip()

    async def test_ahead_after_local_commit(self, tmp_path: Path) -> None:
        bare = await self._seeded_bare(tmp_path)
        repo = tmp_path / "knowledge"
        store = GitStore(repo, remote_branch="main")
        await store.ensure_repo()
        await store.add_remote(str(bare.resolve()))
        await store.pull_from_remote()
        (repo / "local.txt").write_text("y")
        await store.commit(lambda: ["local.txt"], "local change")
        ahead, behind = await store.remote_status()
        assert (ahead, behind) == (1, 0)

    async def test_behind_after_remote_commit(self, tmp_path: Path) -> None:
        bare = await self._seeded_bare(tmp_path)
        repo = tmp_path / "knowledge"
        store = GitStore(repo, remote_branch="main")
        await store.ensure_repo()
        await store.add_remote(str(bare.resolve()))
        await store.pull_from_remote()
        # Add a new commit to the remote via a separate clone.
        worker = tmp_path / "worker"
        subprocess.run(["git", "clone", str(bare.resolve()), str(worker)], check=True)
        subprocess.run(["git", "config", "user.email", "w@test"], cwd=worker, check=True)
        subprocess.run(["git", "config", "user.name", "w"], cwd=worker, check=True)
        (worker / "b.txt").write_text("z")
        subprocess.run(["git", "add", "b.txt"], cwd=worker, check=True)
        subprocess.run(["git", "commit", "-m", "remote change"], cwd=worker, check=True)
        subprocess.run(["git", "push", "origin", "main"], cwd=worker, check=True)
        ahead, behind = await store.remote_status()
        assert (ahead, behind) == (0, 1)


# ── GitHttpHandler ───────────────────────────────────────────────────


class TestGitHttpHandlerCgiConversion:
    """_parse_cgi_output response parsing."""

    def _handler(self) -> GitHttpHandler:
        return GitHttpHandler(
            knowledge_root=Path("/tmp"),
            owner_for_session=lambda _session_id: "knowledge",
            repo_lock=lambda _repo: asyncio.Lock(),
            default_branch="main",
        )

    def test_simple_200(self):
        h = self._handler()
        cgi = b"Content-Type: application/x-git\r\n\r\nbody-data"
        status, headers, body = h._parse_cgi_output(cgi)
        assert status == 200
        assert headers["Content-Type"] == "application/x-git"
        assert body == b"body-data"

    def test_explicit_status(self):
        h = self._handler()
        cgi = b"Status: 404 Not Found\r\nContent-Type: text/plain\r\n\r\nnope"
        status, headers, body = h._parse_cgi_output(cgi)
        assert status == 404
        assert body == b"nope"
        assert "Status" not in headers

    def test_lf_only_separator(self):
        h = self._handler()
        cgi = b"Content-Type: text/plain\n\nbody"
        status, _headers, body = h._parse_cgi_output(cgi)
        assert status == 200
        assert body == b"body"

    def test_no_separator_returns_500(self):
        h = self._handler()
        status, _headers, _body = h._parse_cgi_output(b"garbage without separator")
        assert status == 500


_SESSION = GitPrincipal(name="sess-1", repo_name="knowledge", session_id="sess-1")


class TestGitHttpHandlerAuth:
    """_extract_basic_token and authenticate."""

    def test_valid_basic_credentials(self):
        creds = base64.b64encode(b"sess-1:my-token").decode()
        assert GitHttpHandler._extract_basic_credentials(f"Basic {creds}") == ("sess-1", "my-token")

    def test_no_password(self):
        creds = base64.b64encode(b"sess-1:").decode()
        assert GitHttpHandler._extract_basic_credentials(f"Basic {creds}") is None

    def test_no_username(self):
        creds = base64.b64encode(b":my-token").decode()
        assert GitHttpHandler._extract_basic_credentials(f"Basic {creds}") is None

    def test_non_basic_scheme(self):
        assert GitHttpHandler._extract_basic_credentials("Bearer xyz") is None

    def test_garbage(self):
        assert GitHttpHandler._extract_basic_credentials("not-valid") is None

    def test_authenticate_success(self):
        h = GitHttpHandler(
            knowledge_root=Path("/tmp"),
            owner_for_session=lambda _session_id: "knowledge",
            repo_lock=lambda _repo: asyncio.Lock(),
            default_branch="main",
            verify_session_token=lambda sid, tok: sid == "sess-1" and tok == "my-token",
        )
        creds = base64.b64encode(b"sess-1:my-token").decode()
        assert h.authenticate(f"Basic {creds}") == _SESSION

    def test_authenticate_invalid_token(self):
        h = GitHttpHandler(
            knowledge_root=Path("/tmp"),
            owner_for_session=lambda _session_id: "knowledge",
            repo_lock=lambda _repo: asyncio.Lock(),
            default_branch="main",
            verify_session_token=lambda sid, tok: False,
        )
        creds = base64.b64encode(b"sess-1:bad-token").decode()
        assert h.authenticate(f"Basic {creds}") is None

    def test_authenticate_wrong_session(self):
        h = GitHttpHandler(
            knowledge_root=Path("/tmp"),
            owner_for_session=lambda _session_id: "knowledge",
            repo_lock=lambda _repo: asyncio.Lock(),
            default_branch="main",
            verify_session_token=lambda sid, tok: sid == "sess-1" and tok == "tok",
        )
        creds = base64.b64encode(b"sess-2:tok").decode()
        assert h.authenticate(f"Basic {creds}") is None

    def test_authenticate_no_header(self):
        h = GitHttpHandler(
            knowledge_root=Path("/tmp"),
            owner_for_session=lambda _session_id: "knowledge",
            repo_lock=lambda _repo: asyncio.Lock(),
            default_branch="main",
            verify_session_token=lambda sid, tok: True,
        )
        assert h.authenticate(None) is None

    def test_case_insensitive_scheme(self):
        creds = base64.b64encode(b"u:tok").decode()
        assert GitHttpHandler._extract_basic_credentials(f"basic {creds}") == ("u", "tok")


class TestGitHttpHandlerHandle:
    """Integration-level tests for the handle() method."""

    def _handler(self) -> GitHttpHandler:
        return GitHttpHandler(
            knowledge_root=Path("/tmp"),
            owner_for_session=lambda _session_id: "knowledge",
            repo_lock=lambda _repo: asyncio.Lock(),
            default_branch="main",
        )

    async def test_forbidden_path_returns_403(self):
        h = self._handler()

        status, _headers, _body = await h.handle(
            principal=_SESSION,
            method="GET",
            path="/git/etc/passwd",
            query_string="",
            content_type=None,
            content_encoding=None,
            body=None,
        )
        assert status == 403

    async def test_allowed_path_without_dot_git(self):
        h = self._handler()

        # /git/knowledge/info/refs → PATH_INFO=/knowledge/info/refs → allowed
        # (will fail with 500 because no actual git repo, but should NOT be 403)
        status, _headers, _body = await h.handle(
            principal=_SESSION,
            method="GET",
            path="/git/knowledge/info/refs",
            query_string="service=git-upload-pack",
            content_type=None,
            content_encoding=None,
            body=None,
        )
        assert status != 403

    @needs_git
    async def test_get_without_body_spawns_backend_without_stdin_pipe(self, tmp_path: Path):
        subprocess.run(["git", "init", "--bare", "-q", str(tmp_path / "knowledge")], check=True)
        h = GitHttpHandler(
            knowledge_root=tmp_path,
            owner_for_session=lambda _session_id: "knowledge",
            repo_lock=lambda _repo: asyncio.Lock(),
            default_branch="main",
        )
        spawn = AsyncMock(wraps=asyncio.create_subprocess_exec)

        with patch("carapace.git.http.asyncio.create_subprocess_exec", spawn):
            status, _headers, body = await h.handle(
                principal=_SESSION,
                method="GET",
                path="/git/knowledge/info/refs",
                query_string="service=git-upload-pack",
                content_type=None,
                content_encoding=None,
                body=None,
            )

        assert status == 200
        assert b"# service=git-upload-pack" in body
        assert spawn.await_args.kwargs["stdin"] == asyncio.subprocess.DEVNULL

    @needs_git
    async def test_gzipped_upload_pack_request_gets_a_pack(self, tmp_path: Path):
        repo = tmp_path / "knowledge"

        def git(*args: str) -> str:
            return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout

        repo.mkdir()
        git("init", "-q", "-b", "main")
        git("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "server")
        h = GitHttpHandler(
            knowledge_root=tmp_path,
            owner_for_session=lambda _session_id: "knowledge",
            repo_lock=lambda _repo: asyncio.Lock(),
            default_branch="main",
        )

        def pkt(line: str) -> bytes:
            return f"{len(line) + 5:04x}{line}\n".encode()

        # A fetch from a clone with local commits the server lacks: past ~16 haves the request exceeds
        # 1 KiB and git gzips it.
        haves = b"".join(pkt(f"have {os.urandom(20).hex()}") for _ in range(20))
        negotiation = pkt(f"want {git('rev-parse', 'HEAD').strip()}") + b"0000" + haves + pkt("done")

        status, _headers, body = await h.handle(
            principal=_SESSION,
            method="POST",
            path="/git/knowledge/git-upload-pack",
            query_string="",
            content_type="application/x-git-upload-pack-request",
            content_encoding="gzip",
            body=_stream(gzip.compress(negotiation)),
        )

        assert status == 200
        assert b"PACK" in body

    async def test_path_traversal_returns_403(self):
        h = self._handler()

        status, _headers, _body = await h.handle(
            principal=_SESSION,
            method="GET",
            path="/git/knowledge/../otherrepo/info/refs",
            query_string="",
            content_type=None,
            content_encoding=None,
            body=None,
        )
        assert status == 403

    async def test_backslash_in_path_returns_403(self):
        h = self._handler()

        status, _headers, _body = await h.handle(
            principal=_SESSION,
            method="GET",
            path="/git/knowledge\\evil",
            query_string="",
            content_type=None,
            content_encoding=None,
            body=None,
        )
        assert status == 403

    async def test_cross_user_repo_path_returns_403(self):
        h = GitHttpHandler(
            knowledge_root=Path("/tmp/knowledges"),
            owner_for_session=lambda session_id: "thies" if session_id == "sess-1" else "ada",
            repo_lock=lambda _repo: asyncio.Lock(),
            default_branch="main",
        )

        status, _headers, _body = await h.handle(
            principal=GitPrincipal(name="sess-1", repo_name="thies", session_id="sess-1"),
            method="GET",
            path="/git/ada/info/refs",
            query_string="service=git-upload-pack",
            content_type=None,
            content_encoding=None,
            body=None,
        )

        assert status == 403


@needs_git
class TestGitHttpPush:
    """Pushes of a real git client through the sandbox API, with the pre-receive hook's review stubbed."""

    @pytest.fixture
    async def receiver(self, tmp_path: Path) -> GitStore:
        receiver = GitStore(tmp_path / "thies")
        await receiver.ensure_repo()
        (receiver.repo_dir / "note.md").write_text("initial\n")
        await receiver.commit(lambda: ["note.md"], "initial")
        return receiver

    @pytest.fixture
    def handler(self, tmp_path: Path, receiver: GitStore, sentinel_api: SentinelStub) -> GitHttpHandler:
        sentinel_api.handler = GitHttpHandler(
            knowledge_root=tmp_path,
            owner_for_session=lambda _session_id: "thies",
            repo_lock=lambda _repo: receiver.lock,
            default_branch="main",
            api_port=sentinel_api.server.sockets[0].getsockname()[1],
            verify_session_token=lambda _session_id, _token: True,
            on_push_success=AsyncMock(),
        )
        return sentinel_api.handler

    @pytest.fixture
    async def sender(
        self, tmp_path: Path, receiver: GitStore, handler: GitHttpHandler, monkeypatch: pytest.MonkeyPatch
    ) -> AsyncIterator[GitStore]:
        """A clone that talks to the sandbox API over HTTP."""
        engine = MagicMock()
        engine.attach_sandbox_call.return_value = contextlib.nullcontext()
        monkeypatch.setattr(srv, "_engine", engine, raising=False)
        monkeypatch.setattr(srv, "_git_handler", handler, raising=False)
        # No credential helper or proxy of the machine that runs the tests.
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        monkeypatch.setenv("no_proxy", "127.0.0.1")
        with socket.create_server(("127.0.0.1", 0)) as listener:
            server = uvicorn.Server(uvicorn.Config(srv.sandbox_app, log_config=None))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            sender = GitStore(tmp_path / "sender")
            url = f"http://sess-1:token@127.0.0.1:{listener.getsockname()[1]}/git/thies"
            code, output = await sender._run("clone", url, str(sender.repo_dir), cwd=tmp_path)
            assert code == 0, output
            await sender._run("config", "user.name", "Test")
            await sender._run("config", "user.email", "test@example.com")
            yield sender
            server.should_exit = True
            await serving

    async def _commit_random(self, sender: GitStore, size: int) -> None:
        (sender.repo_dir / "data.bin").write_bytes(os.urandom(size))
        await sender.commit(lambda: ["data.bin"], "add data")

    async def test_a_chunked_push_arrives(
        self, sender: GitStore, receiver: GitStore, sentinel_api: SentinelStub
    ) -> None:
        # Over http.postBuffer (1 MiB), the client sends the pack chunked.
        await self._commit_random(sender, 3 * 1024 * 1024)

        code, output = await sender._run("push", "origin", "HEAD:main")

        assert code == 0, output
        assert await receiver.head_sha() == await sender.head_sha()
        [payload] = sentinel_api.requests
        assert payload["change"]["paths"] == [{"path": "data.bin", "added": None, "removed": None}]

    @pytest.mark.parametrize("post_buffer", ["1m", "10m"], ids=["chunked", "with_content_length"])
    async def test_a_pack_over_the_limit_is_refused_with_the_limit(
        self, sender: GitStore, receiver: GitStore, sentinel_api: SentinelStub, post_buffer: str
    ) -> None:
        before = await receiver.head_sha()
        await receiver._run("config", "receive.maxInputSize", "100k")
        await self._commit_random(sender, 3 * 1024 * 1024)

        code, output = await sender._run("-c", f"http.postBuffer={post_buffer}", "push", "origin", "HEAD:main")

        assert code != 0
        assert "pack exceeds maximum allowed size (100.00 KiB)" in output
        assert sentinel_api.requests == []
        assert await receiver.head_sha() == before
        assert (await sender._run("fetch", "origin"))[0] == 0

    async def test_a_small_pack_that_unpacks_to_a_huge_object_is_refused(
        self, sender: GitStore, receiver: GitStore, sentinel_api: SentinelStub, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("carapace.git.http._PUSH_ALLOC_LIMIT", "8m")
        before = await receiver.head_sha()
        message = sender.repo_dir / "message"
        message.write_text("x" * 10 * 1024 * 1024)
        _, huge = await sender._run("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-F", str(message))

        code, output = await sender._run("push", "origin", f"{huge}:refs/heads/main")

        assert code != 0
        assert "attempting to allocate" in output
        assert sentinel_api.requests == []
        assert await receiver.head_sha() == before

    async def test_a_text_file_over_10_mib_counts_as_binary(
        self, sender: GitStore, receiver: GitStore, sentinel_api: SentinelStub
    ) -> None:
        (sender.repo_dir / "large.txt").write_bytes(b"line\n" * (11 * 1024 * 1024 // 5))
        (sender.repo_dir / "small.txt").write_bytes(b"line\n")
        await sender.commit(lambda: ["large.txt", "small.txt"], "add text")

        code, output = await sender._run("push", "origin", "HEAD:main")

        assert code == 0, output
        [payload] = sentinel_api.requests
        assert payload["change"]["paths"] == [
            {"path": "large.txt", "added": None, "removed": None},
            {"path": "small.txt", "added": 1, "removed": 0},
        ]
        # In the repo's config it would keep the repack from delta-compressing large files.
        assert (await receiver._run("config", "core.bigFileThreshold")) == (1, "")

    async def _push_body(self, sender: GitStore, capabilities: str = "report-status") -> bytes:
        """The body of a push of the sender's HEAD to main, as a git client sends it."""
        old, new = [(await sender._run("rev-parse", rev))[1] for rev in ("origin/main", "HEAD")]
        pack = subprocess.run(
            ["git", "pack-objects", "--stdout", "--revs", "-q"],
            cwd=sender.repo_dir,
            input=f"{new}\n^{old}\n".encode(),
            stdout=subprocess.PIPE,
            check=True,
        ).stdout
        command = f"{old} {new} refs/heads/main\0{capabilities}".encode()
        return f"{len(command) + 4:04x}".encode() + command + b"0000" + pack

    async def _send(self, sender: GitStore, share: float, capabilities: str = "report-status") -> asyncio.StreamWriter:
        """Push the sender's HEAD by hand, sending only *share* of the body and not the end of the request."""
        body = await self._push_body(sender, capabilities)
        sent = body[: int(len(body) * share)]
        _, url = await sender._run("remote", "get-url", "origin")
        _reader, writer = await asyncio.open_connection("127.0.0.1", urlsplit(url).port)
        writer.write(
            b"POST /git/thies/git-receive-pack HTTP/1.1\r\nHost: carapace\r\n"
            b"Authorization: Basic " + base64.b64encode(b"sess-1:token") + b"\r\n"
            b"Content-Type: application/x-git-receive-pack-request\r\nTransfer-Encoding: chunked\r\n\r\n"
            + f"{len(sent):x}\r\n".encode()
            + sent
            + b"\r\n"
        )
        await writer.drain()
        return writer

    @pytest.mark.parametrize("capabilities", ["report-status", ""], ids=["report", "no_report"])
    async def test_a_push_lands_as_usual_if_the_client_leaves_after_the_pack(
        self,
        sender: GitStore,
        receiver: GitStore,
        handler: GitHttpHandler,
        sentinel_api: SentinelStub,
        capabilities: str,
    ) -> None:
        pushed = asyncio.Event()
        handler._on_push_success = AsyncMock(side_effect=lambda _repo: pushed.set())
        await self._commit_random(sender, 100_000)

        sentinel_api.may_answer.clear()
        client = await self._send(sender, 1, capabilities)
        async with asyncio.timeout(10):
            await sentinel_api.review_started.wait()
            client.close()
            await client.wait_closed()
            sentinel_api.may_answer.set()
            await pushed.wait()

        assert await receiver.head_sha() == await sender.head_sha()
        assert not handler._push_locks["thies"].locked()

    async def test_a_review_has_no_time_limit_and_blocks_no_other_push(
        self, sender: GitStore, receiver: GitStore, handler: GitHttpHandler, sentinel_api: SentinelStub
    ) -> None:
        sentinel_api.responses.append((200, b'{"verdict": "allow"}'))
        await self._commit_random(sender, 1000)

        sentinel_api.may_answer.clear()
        waiting = asyncio.create_task(sender._run("push", "origin", "HEAD:main"))
        await sentinel_api.review_started.wait()
        sentinel_api.review_started.clear()
        other = asyncio.create_task(sender._run("push", "origin", "HEAD:refs/heads/other"))
        async with asyncio.timeout(10):
            await sentinel_api.review_started.wait()
        assert [push.time_limit.when() for push in handler._pushes.values()] == [None, None]
        sentinel_api.may_answer.set()

        for push in (waiting, other):
            code, output = await push
            assert code == 0, output
        assert await receiver.head_sha() == await sender.head_sha()
        assert isinstance(handler._on_push_success, AsyncMock)
        assert handler._on_push_success.await_count == 2

    async def test_a_push_approved_after_more_than_the_time_limit_succeeds(
        self,
        sender: GitStore,
        receiver: GitStore,
        handler: GitHttpHandler,
        sentinel_api: SentinelStub,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("carapace.git.http._BACKEND_TIMEOUT_SECONDS", 5)
        monkeypatch.setattr("carapace.git.http._STOP_GRACE_SECONDS", 0.1)
        await self._commit_random(sender, 1000)

        sentinel_api.may_answer.clear()
        push = asyncio.create_task(sender._run("push", "origin", "HEAD:main"))
        await sentinel_api.review_started.wait()
        await asyncio.sleep(5.5)
        sentinel_api.may_answer.set()
        code, output = await push

        assert code == 0, output
        assert await receiver.head_sha() == await sender.head_sha()
        assert isinstance(handler._on_push_success, AsyncMock)
        handler._on_push_success.assert_awaited_once_with("thies")

    async def _push_with_slow_update(
        self,
        sender: GitStore,
        receiver: GitStore,
        sentinel_api: SentinelStub,
        monkeypatch: pytest.MonkeyPatch,
        seconds: float,
    ) -> tuple[int, str]:
        """An approved push whose refs take git *seconds* to update, with a limit of half a second for it."""
        hook = receiver.repo_dir / ".git" / "hooks" / "update"
        hook.write_text(f"#!/bin/sh\nsleep {seconds}\n")
        hook.chmod(0o755)
        await self._commit_random(sender, 1000)
        sentinel_api.may_answer.clear()
        push = asyncio.create_task(sender._run("push", "origin", "HEAD:main"))
        await sentinel_api.review_started.wait()
        monkeypatch.setattr("carapace.git.http._BACKEND_TIMEOUT_SECONDS", 0.5)
        sentinel_api.may_answer.set()
        return await push

    async def test_a_push_that_lands_in_its_grace_period_is_reported_as_landed(
        self,
        sender: GitStore,
        receiver: GitStore,
        handler: GitHttpHandler,
        sentinel_api: SentinelStub,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("carapace.git.http._STOP_GRACE_SECONDS", 30)

        code, output = await self._push_with_slow_update(sender, receiver, sentinel_api, monkeypatch, 1.5)

        assert code == 0, output
        assert await receiver.head_sha() == await sender.head_sha()
        assert isinstance(handler._on_push_success, AsyncMock)
        handler._on_push_success.assert_awaited_once_with("thies")

    async def test_a_git_that_hangs_after_the_review_is_stopped_without_a_trace(
        self,
        sender: GitStore,
        receiver: GitStore,
        handler: GitHttpHandler,
        sentinel_api: SentinelStub,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("carapace.git.http._STOP_GRACE_SECONDS", 0.1)
        before = await receiver.head_sha()

        async with asyncio.timeout(30):
            code, output = await self._push_with_slow_update(sender, receiver, sentinel_api, monkeypatch, 60)

        assert code != 0
        assert "504" in output
        assert await receiver.head_sha() == before
        assert not handler._push_locks["thies"].locked()
        assert not list((receiver.repo_dir / ".git" / "objects").glob("tmp_objdir-incoming-*"))

    async def test_a_push_too_many_is_refused_until_another_has_ended(
        self,
        sender: GitStore,
        receiver: GitStore,
        sentinel_api: SentinelStub,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("carapace.git.http._MAX_PUSHES_IN_PROGRESS", 1)
        sentinel_api.responses.append((200, b'{"verdict": "allow"}'))
        await self._commit_random(sender, 1000)
        sentinel_api.may_answer.clear()
        waiting = asyncio.create_task(sender._run("push", "origin", "HEAD:refs/heads/waiting"))
        await sentinel_api.review_started.wait()
        # Sent chunked, so that the client is still sending when the answer is known.
        await self._commit_random(sender, 3 * 1024 * 1024)

        code, output = await sender._run("push", "origin", "HEAD:main")

        assert code != 0
        assert "DENIED: 1 pushes to this repository are in progress or wait for the user's approval" in output
        assert len(sentinel_api.requests) == 1
        assert list((receiver.repo_dir / ".git" / "objects").glob("tmp_objdir-incoming-*")), "the waiting push is kept"
        sentinel_api.may_answer.set()
        assert (await waiting)[0] == 0
        code, output = await sender._run("push", "origin", "HEAD:main")
        assert code == 0, output

    async def test_a_denied_push_has_no_follow_up_work(
        self, sender: GitStore, handler: GitHttpHandler, sentinel_api: SentinelStub
    ) -> None:
        sentinel_api.responses[:] = [(200, b'{"verdict": "deny", "reason": "no"}')]
        await self._commit_random(sender, 1000)

        code, output = await sender._run("push", "origin", "HEAD:main")

        assert code != 0
        assert "Push rejected: no" in output
        assert isinstance(handler._on_push_success, AsyncMock)
        handler._on_push_success.assert_not_awaited()

    async def test_a_branch_that_moves_during_the_review_is_left_alone(
        self, sender: GitStore, receiver: GitStore, handler: GitHttpHandler, sentinel_api: SentinelStub
    ) -> None:
        await self._commit_random(sender, 1000)

        sentinel_api.may_answer.clear()
        push = asyncio.create_task(sender._run("push", "origin", "HEAD:main"))
        await sentinel_api.review_started.wait()
        (receiver.repo_dir / "archive.md").write_text("committed by the server\n")
        await receiver.commit(lambda: ["archive.md"], "server commit")
        sentinel_api.may_answer.set()
        code, output = await push

        assert code != 0
        assert "DENIED: refs/heads/main changed during the review; fetch, merge and push again" in output
        assert await receiver._run("status", "--short") == (0, "")
        assert isinstance(handler._on_push_success, AsyncMock)
        handler._on_push_success.assert_not_awaited()

    def _stop_at_landing(self, receiver: GitStore, tmp_path: Path) -> tuple[Path, Path]:
        """Let git stop after the review, just before it updates branch and working tree, until it is released.

        Returns a FIFO that says that git has stopped there and one that releases it.
        """
        landing, release = tmp_path / "landing", tmp_path / "release"
        os.mkfifo(landing)
        os.mkfifo(release)
        # Git runs the update hook after the pre-receive hook and before it touches the working tree.
        hook = receiver.repo_dir / ".git" / "hooks" / "update"
        hook.write_text(f"#!/bin/sh\necho landing > {landing}\nread go < {release}\n")
        hook.chmod(0o755)
        return landing, release

    async def _commit_while_waiting_for(self, receiver: GitStore, lock: _WatchedLock) -> asyncio.Task[bool]:
        """Start a server commit and return once it is done or waits for *lock*."""

        def write_archive() -> list[str]:
            (receiver.repo_dir / "archive.md").write_text("committed by the server\n")
            return ["archive.md"]

        commit = asyncio.create_task(receiver.commit(write_archive, "server commit"))
        contended = asyncio.create_task(lock.contended.wait())
        await asyncio.wait([commit, contended], return_when=asyncio.FIRST_COMPLETED)
        contended.cancel()
        return commit

    async def test_a_server_commit_waits_while_a_push_lands(
        self, sender: GitStore, receiver: GitStore, handler: GitHttpHandler, tmp_path: Path
    ) -> None:
        receiver.lock = lock = _WatchedLock()
        landing, release = self._stop_at_landing(receiver, tmp_path)
        await self._commit_random(sender, 1000)

        push = asyncio.create_task(sender._run("push", "origin", "HEAD:main"))
        async with asyncio.timeout(30):
            await asyncio.to_thread(landing.read_text)
            commit = await self._commit_while_waiting_for(receiver, lock)
            await asyncio.to_thread(release.write_text, "go\n")
            code, output = await push
            assert await commit

        assert code == 0, output
        assert await receiver._run("status", "--short") == (0, "")
        assert await receiver._run("log", "--format=%s") == (0, "server commit\nadd data\ninitial")
        assert isinstance(handler._on_push_success, AsyncMock)
        handler._on_push_success.assert_awaited_once_with("thies")

    async def test_a_client_that_keeps_its_request_open_does_not_hold_up_server_commits(
        self, sender: GitStore, receiver: GitStore, handler: GitHttpHandler, tmp_path: Path
    ) -> None:
        receiver.lock = lock = _WatchedLock()
        landing, release = self._stop_at_landing(receiver, tmp_path)
        await self._commit_random(sender, 1000)
        pushed = await self._push_body(sender)

        async def body() -> AsyncIterator[bytes]:
            yield pushed
            await asyncio.Event().wait()

        push = asyncio.create_task(
            handler.handle(
                principal=GitPrincipal(name="sess-1", repo_name="thies", session_id="sess-1"),
                method="POST",
                path="/git/thies/git-receive-pack",
                query_string="",
                content_type="application/x-git-receive-pack-request",
                content_encoding=None,
                body=body(),
            )
        )
        async with asyncio.timeout(30):
            await asyncio.to_thread(landing.read_text)
            commit = await self._commit_while_waiting_for(receiver, lock)
            await asyncio.to_thread(release.write_text, "go\n")
            assert await commit

        assert not push.done()
        assert await receiver._run("log", "--format=%s") == (0, "server commit\nadd data\ninitial")
        push.cancel()
        with pytest.raises(asyncio.CancelledError):
            await push

    async def test_a_server_that_stops_during_the_review_refuses_the_push(
        self,
        sender: GitStore,
        receiver: GitStore,
        handler: GitHttpHandler,
        sentinel_api: SentinelStub,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("carapace.git.http._STOP_GRACE_SECONDS", 0.1)
        requests: list[asyncio.Task[Any] | None] = []
        respond = handler._respond

        async def remember_request(*args: Any) -> tuple[int, dict[str, str], bytes]:
            requests.append(asyncio.current_task())
            return await respond(*args)

        monkeypatch.setattr(handler, "_respond", remember_request)
        before = await receiver.head_sha()
        await self._commit_random(sender, 1000)

        sentinel_api.may_answer.clear()
        push = asyncio.create_task(sender._run("push", "origin", "HEAD:main"))
        await sentinel_api.review_started.wait()
        request = requests[-1]
        assert request is not None
        request.cancel()
        code, _output = await push
        # The review ends after its push: it must neither approve it nor keep the lock.
        sentinel_api.may_answer.set()

        assert code != 0
        assert await receiver.head_sha() == before
        async with asyncio.timeout(10), handler._push_locks["thies"]:
            pass
        assert handler._pushes == {}

    async def test_a_git_that_hangs_is_stopped_with_its_hook(
        self, sender: GitStore, receiver: GitStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("carapace.git.http._BACKEND_TIMEOUT_SECONDS", 5)
        monkeypatch.setattr("carapace.git.http._STOP_GRACE_SECONDS", 0.1)
        # Held open by the hook and its child: the read ends once both are gone.
        alive = tmp_path / "alive"
        os.mkfifo(alive)
        hook = receiver.repo_dir / ".git" / "hooks" / "pre-receive"
        hook.write_text(f"#!/bin/sh\nexec 9> {alive}\necho started >&9\nsleep 60\n")
        before = await receiver.head_sha()
        await self._commit_random(sender, 1000)

        hook_ended = asyncio.create_task(asyncio.to_thread(alive.read_text))
        code, output = await sender._run("push", "origin", "HEAD:main")

        assert code != 0
        assert "504" in output
        async with asyncio.timeout(30):
            assert await hook_ended == "started\n"
        assert await receiver.head_sha() == before

    async def test_a_client_that_leaves_during_the_upload_leaves_nothing_behind(
        self, sender: GitStore, receiver: GitStore, handler: GitHttpHandler, sentinel_api: SentinelStub
    ) -> None:
        before = await receiver.head_sha()
        await self._commit_random(sender, 100_000)

        client = await self._send(sender, 0.5)
        client.close()
        await client.wait_closed()
        # The next push waits for the lock, so git is done with the first one when it is reviewed.
        code, output = await sender._run("push", "origin", "HEAD~1:refs/heads/other")

        assert code == 0, output
        assert [payload["ref"] for payload in sentinel_api.requests] == ["refs/heads/other"]
        assert await receiver.head_sha() == before
        assert not list((receiver.repo_dir / ".git" / "objects").glob("tmp_objdir-incoming-*"))
        # Once for the second push, not for the one that broke off.
        assert isinstance(handler._on_push_success, AsyncMock)
        handler._on_push_success.assert_awaited_once_with("thies")

    async def test_the_options_of_a_push_do_not_apply_to_a_fetch(self, sender: GitStore) -> None:
        await self._commit_random(sender, 1000)
        spawn = AsyncMock(wraps=asyncio.create_subprocess_exec)

        with patch("carapace.git.http.asyncio.create_subprocess_exec", spawn):
            assert (await sender._run("fetch", "origin"))[0] == 0
            fetches = [call for call in spawn.await_args_list if "http-backend" in call.args]
            assert (await sender._run("push", "origin", "HEAD:main"))[0] == 0

        push = [call for call in spawn.await_args_list if "http-backend" in call.args][-1]
        assert {call.args for call in fetches} == {("git", "http-backend")}
        assert not any("GIT_ALLOC_LIMIT" in call.kwargs["env"] for call in fetches)
        assert push.args == ("git", *_PUSH_GIT_OPTIONS, "http-backend")
        assert push.kwargs["env"]["GIT_ALLOC_LIMIT"] == "64m"

    async def test_a_stalled_upload_times_out_and_blocks_only_its_own_repo(
        self, receiver: GitStore, handler: GitHttpHandler, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        loop = asyncio.get_running_loop()
        complaints: list[dict[str, Any]] = []
        loop.set_exception_handler(lambda _loop, context: complaints.append(context))
        await GitStore(receiver.repo_dir.parent / "ada").ensure_repo()
        uploading = asyncio.Event()

        async def stalled() -> AsyncIterator[bytes]:
            yield b"00"
            uploading.set()
            await asyncio.Event().wait()

        async def push(repo: str, body: AsyncIterator[bytes]) -> int:
            status, _headers, _body = await handler.handle(
                principal=GitPrincipal(name="sess-1", repo_name=repo, session_id="sess-1"),
                method="POST",
                path=f"/git/{repo}/git-receive-pack",
                query_string="",
                content_type="application/x-git-receive-pack-request",
                content_encoding=None,
                body=body,
            )
            return status

        monkeypatch.setattr("carapace.git.http._BACKEND_TIMEOUT_SECONDS", 2)
        stalled_push = asyncio.create_task(push("thies", stalled()))
        await uploading.wait()

        assert await push("ada", _stream(b"0000")) == 200
        assert not stalled_push.done()
        assert await stalled_push == 504
        gc.collect()
        await asyncio.sleep(0)
        assert complaints == []

    async def test_waiting_for_another_push_does_not_count_towards_the_time_limit(
        self, receiver: GitStore, handler: GitHttpHandler
    ) -> None:
        uploading = asyncio.Event()

        async def body() -> AsyncIterator[bytes]:
            uploading.set()
            await asyncio.Event().wait()
            yield b""

        async with handler._push_locks["thies"]:
            push = asyncio.create_task(
                handler.handle(
                    principal=GitPrincipal(name="sess-1", repo_name="thies", session_id="sess-1"),
                    method="POST",
                    path="/git/thies/git-receive-pack",
                    query_string="",
                    content_type="application/x-git-receive-pack-request",
                    content_encoding=None,
                    body=body(),
                )
            )
            await asyncio.sleep(0.2)
            its_turn = asyncio.get_running_loop().time()
        await uploading.wait()

        [waiting] = handler._pushes.values()
        deadline = waiting.time_limit.when()
        assert deadline is not None
        assert deadline >= its_turn + 120
        push.cancel()
        with pytest.raises(asyncio.CancelledError):
            await push

    async def test_a_cleanup_that_fails_does_not_affect_the_push(
        self, sender: GitStore, receiver: GitStore, handler: GitHttpHandler, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (receiver.repo_dir / ".git" / "objects" / "tmp_objdir-incoming-old").mkdir()
        monkeypatch.setattr("carapace.git.http.shutil.rmtree", MagicMock(side_effect=PermissionError("denied")))
        await self._commit_random(sender, 1000)

        code, output = await sender._run("push", "origin", "HEAD:main")

        assert code == 0, output
        assert isinstance(handler._on_push_success, AsyncMock)
        handler._on_push_success.assert_awaited_once_with("thies")


def _bare_repo_with_a_commit(root: Path, name: str) -> Path:
    repo = root / name
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "seed",
        ],
        check=True,
    )
    return repo


class TestPreSessionGitAccess:
    """A hot sandbox's pre-session token may fetch its user's repo and do nothing else."""

    def _handler(self, root: Path) -> GitHttpHandler:
        def repo_for_pre_session(name: str, token: str) -> str | None:
            return "thies" if (name, token) == ("pool-aa", "pre-token") else None

        return GitHttpHandler(
            knowledge_root=root,
            owner_for_session=lambda _session_id: "thies",
            repo_lock=lambda _repo: asyncio.Lock(),
            default_branch="main",
            verify_session_token=lambda sid, tok: (sid, tok) == ("sess-1", "session-token"),
            repo_for_pre_session=repo_for_pre_session,
        )

    @staticmethod
    def _basic(user: str, token: str) -> str:
        return "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()

    def test_a_pre_session_token_authenticates_without_a_session(self, tmp_path: Path):
        h = self._handler(tmp_path)

        assert h.authenticate(self._basic("pool-aa", "pre-token")) == GitPrincipal(
            name="pool-aa", repo_name="thies", session_id=None
        )
        assert h.authenticate(self._basic("pool-bb", "pre-token")) is None
        assert h.authenticate(self._basic("pool-aa", "session-token")) is None

    async def _request(
        self, h: GitHttpHandler, method: str, path: str, query: str = "", body: bytes | None = None
    ) -> int:
        principal = h.authenticate(self._basic("pool-aa", "pre-token"))
        assert principal is not None
        status, _headers, _body = await h.handle(
            principal=principal,
            method=method,
            path=path,
            query_string=query,
            content_type=None,
            content_encoding=None,
            body=None if body is None else _stream(body),
        )
        return status

    @needs_git
    async def test_a_pre_session_token_may_fetch_its_users_repo(self, tmp_path: Path):
        _bare_repo_with_a_commit(tmp_path, "thies")

        assert (
            await self._request(self._handler(tmp_path), "GET", "/git/thies/info/refs", "service=git-upload-pack")
            == 200
        )

    @needs_git
    @pytest.mark.parametrize(
        ("method", "path", "query"),
        [
            ("GET", "/git/thies/info/refs", "service=git-receive-pack"),
            ("POST", "/git/thies/git-receive-pack", ""),
            # The dumb protocol reads files directly; a fetch needs none of it.
            ("GET", "/git/thies/HEAD", ""),
            ("GET", "/git/thies/info/refs", ""),
        ],
    )
    async def test_a_pre_session_token_may_not_push_or_read_anything_else(
        self, tmp_path: Path, method: str, path: str, query: str
    ):
        _bare_repo_with_a_commit(tmp_path, "thies")

        assert await self._request(self._handler(tmp_path), method, path, query, body=b"0000") == 403

    @needs_git
    async def test_a_pre_session_token_may_not_fetch_another_users_repo(self, tmp_path: Path):
        _bare_repo_with_a_commit(tmp_path, "thies")
        _bare_repo_with_a_commit(tmp_path, "ada")
        h = self._handler(tmp_path)

        assert await self._request(h, "GET", "/git/ada/info/refs", "service=git-upload-pack") == 403
        assert await self._request(h, "POST", "/git/ada/git-upload-pack", body=b"0000") == 403


class TestParseLastCommits:
    """Folding a ``git log -z --name-only`` walk into one commit per child."""

    def _record(self, short: str, ts: int, subject: str, paths: list[str]) -> str:
        full = short * 5 + short[:5]  # 45 chars, stands in for a 40-char hash
        return "\x01" + "\x00".join([full[:40], short, str(ts), subject, *paths])

    def test_newest_commit_per_child_wins(self):
        out = self._record("aaa1111", 1_780_000_100, "newer", ["skills/weather/SKILL.md"]) + self._record(
            "bbb2222", 1_780_000_000, "older", ["skills/weather/SKILL.md", "skills/web/SKILL.md"]
        )

        found = _parse_last_commits(out, "skills/")

        assert found["weather"].short == "aaa1111"
        assert found["weather"].subject == "newer"
        assert found["web"].short == "bbb2222"

    def test_nested_paths_fold_to_the_child_directory(self):
        out = self._record("aaa1111", 1_780_000_000, "deep", ["skills/weather/src/fetch/api.py"])
        assert list(_parse_last_commits(out, "skills/")) == ["weather"]

    def test_root_listing_uses_empty_prefix(self):
        out = self._record("aaa1111", 1_780_000_000, "root", ["SOUL.md", "skills/weather/SKILL.md"])
        assert sorted(_parse_last_commits(out, "")) == ["SOUL.md", "skills"]

    def test_a_record_separator_in_the_subject_does_not_split_the_record(self):
        """Git accepts \\x01 in a subject. Splitting on it blindly drops every path in
        that commit, so those entries silently fall back to an older one."""
        out = self._record("aaa1111", 1_780_000_000, "pwn\x01deadbeef", ["skills/weather/SKILL.md"])

        found = _parse_last_commits(out, "skills/")

        assert found["weather"].subject == "pwn\x01deadbeef"

    def test_paths_outside_the_prefix_are_ignored(self):
        out = self._record("aaa1111", 1_780_000_000, "other", ["sessions/2026/06/x/conversation.json"])
        assert _parse_last_commits(out, "skills/") == {}

    def test_merge_commits_without_paths_are_skipped(self):
        out = self._record("aaa1111", 1_780_000_100, "merge", []) + self._record(
            "bbb2222", 1_780_000_000, "real", ["skills/weather/SKILL.md"]
        )
        assert _parse_last_commits(out, "skills/")["weather"].short == "bbb2222"

    def test_committed_at_is_utc(self):
        out = self._record("aaa1111", 1_780_000_000, "s", ["skills/weather/SKILL.md"])
        assert _parse_last_commits(out, "skills/")["weather"].committed_at == datetime.fromtimestamp(
            1_780_000_000, tz=UTC
        )

    def test_malformed_records_are_skipped(self):
        out = "\x01truncated" + self._record("aaa1111", 1_780_000_000, "ok", ["skills/web/SKILL.md"])
        assert list(_parse_last_commits(out, "skills/")) == ["web"]


@needs_git
class TestGitStoreLastCommits:
    async def test_reports_newest_commit_per_entry(self, tmp_path: Path):
        store = GitStore(tmp_path / "repo", remote_branch="main")
        await store.ensure_repo()
        (store.repo_dir / "notes").mkdir()
        (store.repo_dir / "notes" / "a.md").write_text("a")
        await store.commit(lambda: ["notes/a.md"], "add a")
        (store.repo_dir / "notes" / "b.md").write_text("b")
        await store.commit(lambda: ["notes/b.md"], "add b")

        found = await store.last_commits("notes")

        assert found["a.md"].subject == "add a"
        assert found["b.md"].subject == "add b"
        assert await store.last_commits("") == {"notes": found["b.md"]}

    async def test_empty_repo_returns_nothing(self, tmp_path: Path):
        store = GitStore(tmp_path / "repo", remote_branch="main")
        await store.ensure_repo()
        assert await store.last_commits("") == {}


def test_parse_last_commits_keeps_full_and_short_hash():
    full = "a" * 40
    out = "\x01" + "\x00".join([full, "aaa1111", "1780000000", "s", "skills/web/SKILL.md"])

    commit = _parse_last_commits(out, "skills/")["web"]

    assert (commit.hash, commit.short) == (full, "aaa1111")


@needs_git
async def test_repos_of_another_owner_stay_usable_without_global_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    global_config = tmp_path / "gitconfig"
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    # Git's own test switch: every repo looks owned by someone else, as with a bind-mounted host dir.
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    stores = [GitStore(tmp_path / name) for name in ("alice", "bob")]

    for store in stores:
        await store.ensure_repo()
    for store in stores:
        (store.repo_dir / "note.md").write_text(store.repo_dir.name)
        assert await store.commit(lambda: ["note.md"], "add note")
        assert await object_id(store.repo_dir, "HEAD:note.md")

    assert not global_config.exists()

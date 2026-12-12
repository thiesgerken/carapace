from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import secrets
import shutil
import signal
from collections import defaultdict
from collections.abc import AsyncGenerator, AsyncIterable, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from loguru import logger

# For the upload and git's own work. The review of a push, which may wait for the user, does not count.
_BACKEND_TIMEOUT_SECONDS = 120
# What git gets to end on its own once the time is up.
_STOP_GRACE_SECONDS = 5
# Per repo, reviews included. Each push keeps several processes and its unpacked objects around until it ends.
_MAX_PUSHES_IN_PROGRESS = 8

# Options for the git commands of a push, the hook's included. They are not in the repo's config, because clones and the
# repack need the opposite: with this threshold, they would send and store every version of a large file in full.
# The last two bound what unpacking keeps in memory: by default, every thread has its own cache of up to 96 MiB.
_PUSH_GIT_OPTIONS = (
    # Larger files count as binary in the hook's review, so git does not load them whole to diff them.
    "-c",
    "core.bigFileThreshold=10m",
    "-c",
    "pack.threads=1",
    "-c",
    "core.deltaBaseCacheLimit=16m",
)
# The largest single allocation of a git process of a push, the hook's included; git fails above it. The pack limit
# counts compressed bytes, so a few KiB can hold an object of any size, and git unpacks it before the hook runs.
_PUSH_ALLOC_LIMIT = "64m"


@dataclass(frozen=True, slots=True)
class GitPrincipal:
    """Who a Git request authenticated as, and the one repo it may reach."""

    # The Basic auth user: a session id, or a hot sandbox's id for a pre-session token.
    name: str
    repo_name: str
    # None for a pre-session token, which may only fetch.
    session_id: str | None


class PushEndedError(Exception):
    """A review was asked for after its push had ended."""

    def __init__(self) -> None:
        super().__init__("The push has already ended")


class _Push:
    """A push in progress, limited in time except while it is reviewed.

    It holds one of two locks at a time. Until its last review, it holds its turn among the pushes to its repo, so that
    only one of them unpacks and diffs at a time. After the last approval, it holds the repo's lock (``GitStore.lock``)
    instead, which keeps the server's commits away while git updates the branch and the working tree.
    """

    def __init__(self, repo_name: str, push_lock: asyncio.Lock, repo_lock: asyncio.Lock) -> None:
        self.repo_name = repo_name
        self.time_limit = asyncio.timeout(None)
        # The verdict on the last ref. The hook stops at the first denial, so it speaks for the whole push.
        self.approved = False
        self._push_lock = push_lock
        self._repo_lock = repo_lock
        self._held: asyncio.Lock | None = None
        self._ended = False

    @contextlib.asynccontextmanager
    async def holding_lock(self) -> AsyncGenerator[None]:
        await self._take_lock(self._push_lock)
        # Only now, because the deadline is fixed here: waiting for other pushes must not count.
        self.time_limit = asyncio.timeout(_BACKEND_TIMEOUT_SECONDS)
        try:
            yield
        finally:
            self.end()

    def end(self) -> None:
        """Git has ended: nothing of the push changes the repo any more."""
        self._ended = True
        self._drop_lock()

    @contextlib.asynccontextmanager
    async def under_review(self, *, last_ref: bool) -> AsyncGenerator[None]:
        """Let other pushes and the server's commits go ahead and stop the clock; afterwards, wait for a lock again
        and restart the clock. After an approval of the *last_ref*, that is the repo's lock: the hook then only checks
        that the refs have not moved, and git lands the push."""
        self._move_time_limit(None)
        self.approved = False
        self._drop_lock()
        try:
            yield
        finally:
            await self._take_lock(self._repo_lock if last_ref and self.approved else self._push_lock)
            if self._ended:
                self._drop_lock()
            else:
                self._move_time_limit(asyncio.get_running_loop().time() + _BACKEND_TIMEOUT_SECONDS)

    def _move_time_limit(self, when: float | None) -> None:
        try:
            self.time_limit.reschedule(when)
        except RuntimeError:
            # The time is up, or git has ended.
            self.approved = False
            raise PushEndedError from None

    async def _take_lock(self, lock: asyncio.Lock) -> None:
        await lock.acquire()
        self._held = lock

    def _drop_lock(self) -> None:
        if self._held is not None:
            self._held.release()
            self._held = None


def _is_fetch(method: str, path_info: str, query_string: str) -> bool:
    """A smart-HTTP fetch or clone: the upload-pack advertisement or an upload-pack request, nothing else."""
    if method == "GET" and path_info.endswith("/info/refs"):
        return parse_qs(query_string).get("service") == ["git-upload-pack"]
    return method == "POST" and path_info.endswith("/git-upload-pack")


async def _feed(stdin: asyncio.StreamWriter, body: AsyncIterable[bytes]) -> None:
    try:
        async for chunk in body:
            # Git stops reading once it refuses a push. The client still sends the rest before it reads the answer.
            # Checked before each write because uvloop raises RuntimeError on writing to a closed transport.
            if stdin.is_closing():
                continue
            stdin.write(chunk)
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                await stdin.drain()
    finally:
        # Also when the time is up: git then finds the request incomplete and refuses it.
        stdin.close()


async def _run_backend(
    git_options: tuple[str, ...],
    env: dict[str, str],
    body: AsyncIterable[bytes] | None,
    time_limit: asyncio.Timeout,
    git_ended: Callable[[], None],
) -> tuple[bytes, bytes]:
    """Run ``git http-backend``, streaming *body* into it; returns its stdout and stderr. Calls *git_ended* as soon as
    git has ended, which can be well before *body* does.

    Raises ``TimeoutError`` if *time_limit* passes. Git has ended by then, so nothing lands afterwards.
    """
    proc = await asyncio.create_subprocess_exec(
        "git",
        *git_options,
        "http-backend",
        stdin=asyncio.subprocess.DEVNULL if body is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        # Its own process group, so that the hook and its git commands can be stopped with it.
        start_new_session=True,
    )
    assert proc.stdout is not None and proc.stderr is not None
    # Every way out of here waits for git, so this task is done or scheduled by then and needs no other reference.
    asyncio.create_task(proc.wait()).add_done_callback(lambda _: git_ended())
    # Read while the body is still coming in: git blocks once its output pipe is full.
    output = asyncio.gather(proc.stdout.read(), proc.stderr.read())
    uploaded = False
    try:
        async with time_limit:
            if body is not None:
                assert proc.stdin is not None
                await _feed(proc.stdin, body)
            uploaded = True
            # Shielded, so that the answer of a git that still ends in its grace period is not lost.
            stdout, stderr = await asyncio.shield(output)
            await proc.wait()
    except TimeoutError:
        if not (await _ended_by_itself(proc) and uploaded):
            await _discard(output)
            raise
        stdout, stderr = await output
    except BaseException:
        await _ended_by_itself(proc)
        await _discard(output)
        raise
    return stdout, stderr


async def _discard(output: asyncio.Future[Any]) -> None:
    output.cancel()
    # Awaited, or asyncio would log that nobody has retrieved the cancellation.
    await asyncio.gather(output, return_exceptions=True)


async def _ended_by_itself(proc: asyncio.subprocess.Process) -> bool:
    """Whether git ends within its grace period; it is stopped if not."""
    try:
        # An incomplete upload ends by itself, and only then does git remove what it has unpacked.
        async with asyncio.timeout(_STOP_GRACE_SECONDS):
            await proc.wait()
    except TimeoutError:
        os.killpg(proc.pid, signal.SIGTERM)
        await proc.wait()
        return False
    return True


def _refusal(reason: str) -> tuple[int, dict[str, str], bytes]:
    """The answer to a push that Git does not get to see. The client shows *reason* as it shows git's own messages."""
    # Side-band channel 3 is for fatal errors. The client reads the message only from a successful response.
    message = b"\x03DENIED: " + reason.encode() + b"\n"
    packet = f"{len(message) + 4:04x}".encode() + message
    return 200, {"Content-Type": "application/x-git-receive-pack-result"}, packet + b"0000"


class GitHttpHandler:
    """Handles Git HTTP requests via ``git http-backend`` CGI.

    Exposed as FastAPI routes on the API server.  Authentication uses
    standard HTTP Basic Auth (``session_id:token``).
    """

    def __init__(
        self,
        *,
        knowledge_root: Path,
        owner_for_session: Callable[[str], str],
        default_branch: str,
        api_port: int = 8320,
        verify_session_token: Callable[[str, str], bool] | None = None,
        # (Basic user, token) -> the repo a pre-session token may fetch, or None.
        repo_for_pre_session: Callable[[str, str], str | None] = lambda _name, _token: None,
        # The lock of the GitStore of the repo of that name, shared with the server's commits.
        repo_lock: Callable[[str], asyncio.Lock],
        on_push_success: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._knowledge_root = knowledge_root
        self._default_branch = default_branch
        self._api_port = api_port
        self._verify_session_token = verify_session_token
        self._repo_for_pre_session = repo_for_pre_session
        self._on_push_success = on_push_success
        self._owner_for_session = owner_for_session
        self._repo_lock = repo_lock
        # One per repo: a client that stalls during its upload must not hold up the pushes to the others.
        self._push_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._pushes: dict[str, _Push] = {}

    @contextlib.asynccontextmanager
    async def review(self, push_id: str, *, last_ref: bool) -> AsyncGenerator[_Push]:
        """Around the review that the hook of the push *push_id* asked for. Raises ``PushEndedError`` if it is over."""
        push = self._pushes.get(push_id)
        if push is None:
            raise PushEndedError
        async with push.under_review(last_ref=last_ref):
            yield push

    def _repo_name_for_session(self, session_id: str) -> str:
        return self._owner_for_session(session_id)

    def authenticate(self, authorization: str | None) -> GitPrincipal | None:
        """Validate an ``Authorization: Basic ...`` header: a session's token, or a hot sandbox's pre-session token.

        Returns the principal on success, ``None`` on failure.
        """

        if not authorization:
            logger.debug("Git auth: no Authorization header (challenge-response expected)")
            return None

        if not self._verify_session_token:
            logger.warning("Git auth failed: no verify_session_token callback")
            return None

        creds = self._extract_basic_credentials(authorization)
        if not creds:
            logger.warning("Git auth failed: malformed Basic credentials")
            return None

        name, token = creds
        if (repo := self._repo_for_pre_session(name, token)) is not None:
            logger.debug(f"Git auth succeeded for the pre-session token of {name}")
            return GitPrincipal(name=name, repo_name=repo, session_id=None)
        if self._verify_session_token(name, token):
            logger.debug(f"Git auth succeeded for session {name}")
            return GitPrincipal(name=name, repo_name=self._repo_name_for_session(name), session_id=name)

        logger.warning(f"Git auth failed: invalid token for {name}")
        return None

    async def handle(
        self,
        principal: GitPrincipal,
        method: str,
        path: str,
        query_string: str,
        content_type: str | None,
        content_encoding: str | None,
        body: AsyncIterable[bytes] | None,
    ) -> tuple[int, dict[str, str], bytes]:
        """Handle a Git HTTP request and return ``(status_code, headers, body)``.

        *body* is streamed into git, so a push takes no memory here. It may end early if the client leaves: git
        refuses an incomplete request, but finishes a push whose pack had arrived.
        """

        # Strip /git/ prefix to get the PATH_INFO for git-http-backend
        # e.g. /git/knowledge/info/refs -> /knowledge/info/refs
        path_info = path
        if path_info.startswith("/git"):
            path_info = path_info[4:]  # remove /git, keep leading /

        # Validate PATH_INFO using Path() to catch traversal segments and
        # normalise double slashes before checking the allowed repo prefix.
        path_obj = Path(path_info)
        repo_name = principal.repo_name
        allowed_prefixes = (f"/{repo_name}/", f"/{repo_name}.git/")
        if (
            ".." in path_obj.parts
            or "\\" in path_info
            or not any(path_info.startswith(prefix) for prefix in allowed_prefixes)
        ):
            logger.warning(f"Rejected git request with unexpected PATH_INFO: {path_info}")
            return 403, {}, b""
        if principal.session_id is None and not _is_fetch(method, path_info, query_string):
            logger.warning(f"Rejected git request of pre-session token {principal.name}: not a fetch ({path_info})")
            return 403, {}, b""

        is_push = "receive-pack" in path

        # Build CGI environment
        cgi_env = {
            "GIT_PROJECT_ROOT": str(self._knowledge_root),
            "GIT_HTTP_EXPORT_ALL": "1",
            "PATH_INFO": path_info,
            "REMOTE_USER": principal.name,
            "REQUEST_METHOD": method,
            "QUERY_STRING": query_string,
            "CONTENT_TYPE": content_type or "",
            # git gzips upload-pack requests over 1 KiB, e.g. a fetch negotiating with many local commits
            "HTTP_CONTENT_ENCODING": content_encoding or "",
            # No CONTENT_LENGTH: the client sends large packs chunked, without one. Git then reads up to the end of
            # stdin, and receive-pack reads it directly, so its refusal of a pack gets through.
            "SERVER_PROTOCOL": "HTTP/1.1",
            "CARAPACE_SESSION_ID": principal.session_id or "",
            "CARAPACE_DEFAULT_BRANCH": self._default_branch,
            "CARAPACE_API_PORT": str(self._api_port),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            # The client reads git's messages, e.g. the pack limit, which some translations do not name.
            "LC_ALL": "C",
        }
        if is_push:
            cgi_env["GIT_ALLOC_LIMIT"] = _PUSH_ALLOC_LIMIT

        if not is_push:
            return await self._respond(
                principal, cgi_env, body, (), asyncio.timeout(_BACKEND_TIMEOUT_SECONDS), lambda: None
            )

        if sum(push.repo_name == repo_name for push in self._pushes.values()) >= _MAX_PUSHES_IN_PROGRESS:
            logger.warning(f"Refused a push of {principal.name}: too many in progress for {repo_name}")
            return await self._refuse_push(body)

        push_id = secrets.token_hex(8)
        cgi_env["CARAPACE_PUSH_ID"] = push_id
        push = self._pushes[push_id] = _Push(repo_name, self._push_locks[repo_name], self._repo_lock(repo_name))
        try:
            async with push.holding_lock():
                response = await self._respond(principal, cgi_env, body, _PUSH_GIT_OPTIONS, push.time_limit, push.end)
        finally:
            del self._pushes[push_id]
            self._remove_abandoned_objects(repo_name)

        # The approval decides, not the response: that says what landed only if the client asked for a report, and
        # nothing after a timeout. A report that only has refusals ("ng") rules out that anything landed.
        _status, _headers, report = response
        nothing_landed = b"ng refs/" in report and b"ok refs/" not in report
        if push.approved and not nothing_landed and self._on_push_success:
            try:
                await self._on_push_success(repo_name)
            except Exception as exc:
                logger.warning(f"Post-push callback failed: {exc}")
        return response

    async def _refuse_push(self, body: AsyncIterable[bytes] | None) -> tuple[int, dict[str, str], bytes]:
        # The client sends its whole request before it reads the answer.
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_BACKEND_TIMEOUT_SECONDS):
                if body is not None:
                    async for _chunk in body:
                        pass
        return _refusal(
            f"{_MAX_PUSHES_IN_PROGRESS} pushes to this repository are in progress or wait for the user's approval. "
            "Wait until one of them has ended, then push again."
        )

    def _remove_abandoned_objects(self, repo_name: str) -> None:
        """Remove what stopped pushes have unpacked: git leaves it behind when it is killed."""
        # Without a push in progress, none of these directories is in use. No await, so no push can start meanwhile.
        if any(push.repo_name == repo_name for push in self._pushes.values()):
            return
        for directory in (self._knowledge_root / repo_name / ".git" / "objects").glob("tmp_objdir-incoming-*"):
            logger.info(f"Removing the objects of a stopped push: {directory}")
            try:
                shutil.rmtree(directory)
            except OSError as exc:
                # The push that has just ended does not depend on it, and the next one tries again.
                logger.error(f"Could not remove {directory}: {exc}")

    async def _respond(
        self,
        principal: GitPrincipal,
        cgi_env: dict[str, str],
        body: AsyncIterable[bytes] | None,
        git_options: tuple[str, ...],
        time_limit: asyncio.Timeout,
        git_ended: Callable[[], None],
    ) -> tuple[int, dict[str, str], bytes]:
        try:
            stdout, stderr = await _run_backend(git_options, cgi_env, body, time_limit, git_ended)
        except TimeoutError:
            logger.error(f"git http-backend timed out for {principal.name}")
            return 504, {}, b""
        except FileNotFoundError:
            logger.error("git http-backend not found — is git installed?")
            return 500, {}, b""
        if stderr:
            logger.debug(f"git http-backend stderr: {stderr.decode(errors='replace')}")
        return self._parse_cgi_output(stdout)

    def _parse_cgi_output(self, cgi_output: bytes) -> tuple[int, dict[str, str], bytes]:
        """Parse CGI output into ``(status_code, headers_dict, body)``."""
        header_end = cgi_output.find(b"\r\n\r\n")
        if header_end == -1:
            header_end = cgi_output.find(b"\n\n")
            if header_end == -1:
                return 500, {}, b""
            sep_len = 2
        else:
            sep_len = 4

        header_block = cgi_output[:header_end]
        body = cgi_output[header_end + sep_len :]

        status_code = 200
        headers: dict[str, str] = {}
        for line in header_block.split(b"\r\n" if b"\r\n" in header_block else b"\n"):
            if line.lower().startswith(b"status:"):
                status_str = line.split(b":", 1)[1].strip().decode()
                # "200 OK" → 200
                status_code = int(status_str.split()[0])
            else:
                if b":" in line:
                    name, _, value = line.partition(b":")
                    headers[name.decode().strip()] = value.decode().strip()

        return status_code, headers, body

    @staticmethod
    def _extract_basic_credentials(header_value: str) -> tuple[str, str] | None:
        """Extract ``(session_id, token)`` from ``Basic base64(session_id:token)``."""
        try:
            scheme, _, encoded = header_value.strip().partition(" ")
            if scheme.lower() != "basic":
                return None
            decoded = base64.b64decode(encoded).decode()
            username, _, password = decoded.partition(":")
            if not username or not password:
                return None
            return username, password
        except Exception:
            return None

from __future__ import annotations

import asyncio
import base64
import contextlib
import os
from collections import defaultdict
from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs

from loguru import logger

_BACKEND_TIMEOUT_SECONDS = 120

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
        # Also when the time is up: git then finds the request incomplete, refuses it and removes what it has
        # unpacked. It would leave that behind if it was killed.
        stdin.close()


async def _run_backend(
    git_options: tuple[str, ...], env: dict[str, str], body: AsyncIterable[bytes] | None
) -> tuple[bytes, bytes]:
    """Run ``git http-backend``, streaming *body* into it; returns its stdout and stderr."""
    proc = await asyncio.create_subprocess_exec(
        "git",
        *git_options,
        "http-backend",
        stdin=asyncio.subprocess.DEVNULL if body is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    assert proc.stdout is not None and proc.stderr is not None
    # Read while the body is still coming in: git blocks once its output pipe is full.
    output = asyncio.gather(proc.stdout.read(), proc.stderr.read())
    if body is not None:
        assert proc.stdin is not None
        await _feed(proc.stdin, body)
    stdout, stderr = await output
    await proc.wait()
    return stdout, stderr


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
        on_push_success: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._knowledge_root = knowledge_root
        self._default_branch = default_branch
        self._api_port = api_port
        self._verify_session_token = verify_session_token
        self._repo_for_pre_session = repo_for_pre_session
        self._on_push_success = on_push_success
        self._owner_for_session = owner_for_session
        # One per repo: a client that stalls during its upload must not hold up the pushes to the others.
        self._push_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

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

        lock: contextlib.AbstractAsyncContextManager[object] = (
            self._push_locks[repo_name] if is_push else contextlib.nullcontext()
        )
        async with lock:
            try:
                async with asyncio.timeout(_BACKEND_TIMEOUT_SECONDS):
                    stdout, stderr = await _run_backend(_PUSH_GIT_OPTIONS if is_push else (), cgi_env, body)
            except TimeoutError:
                logger.error(f"git http-backend timed out for {principal.name}")
                return 504, {}, b""
            except FileNotFoundError:
                logger.error("git http-backend not found — is git installed?")
                return 500, {}, b""

        if stderr:
            logger.debug(f"git http-backend stderr: {stderr.decode(errors='replace')}")

        # Parse CGI output into status, headers, body
        status_code, headers, response_body = self._parse_cgi_output(stdout)

        # Post-push success handling — gate on HTTP status *and* pack protocol.
        # git http-backend returns HTTP 200 and exits 0 even when the
        # pre-receive hook rejects the push; the actual rejection appears as
        # "ng refs/…" in the Git report-status inside the response body.
        # Without "unpack ok" there was no push: the upload broke off, or the client only probed the connection.
        accepted = b"unpack ok" in response_body and b"ng refs/" not in response_body
        if is_push and 200 <= status_code < 300 and accepted and self._on_push_success:
            try:
                await self._on_push_success(repo_name)
            except Exception as exc:
                logger.warning(f"Post-push callback failed: {exc}")

        return status_code, headers, response_body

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

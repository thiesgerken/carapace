from __future__ import annotations

import asyncio
import base64
import contextlib
import ssl
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from loguru import logger

from ..builder.models import CACHE_HOST, cache_path_allowed
from ..security.context import BoundaryEvaluation
from ..spans import span
from .destinations import DestinationPolicy, DestinationRefusedError, ip_literal

_CONNECT_OK = b"HTTP/1.1 200 Connection Established\r\n\r\n"
_PROXY_AUTH_REQUIRED = (
    b"HTTP/1.1 407 Proxy Authentication Required\r\n"
    b'Proxy-Authenticate: Basic realm="carapace"\r\n'
    b"Content-Length: 19\r\nConnection: close\r\n\r\n"
    b"Proxy auth required"
)
_FORBIDDEN_RESPONSE = (
    b"HTTP/1.1 403 Forbidden\r\nContent-Length: 30\r\nConnection: close\r\n\r\nDomain blocked by proxy policy"
)
_NO_APPROVAL_PATH = BoundaryEvaluation(allowed=False, rejection="Domain blocked by proxy policy")
_BAD_REQUEST = b"HTTP/1.1 400 Bad Request\r\nContent-Length: 11\r\nConnection: close\r\n\r\nBad Request"
_RELAY_BUF = 32 * 1024
# Refuses every internal destination; the server passes the operator's exceptions.
_NO_EXCEPTIONS = DestinationPolicy()


def _denied_response(rejection: str) -> bytes:
    """A 403 whose body tells the requesting command why, so it can decide how to continue."""
    body = f"{rejection}\n".encode()
    return (
        b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain; charset=utf-8\r\n"
        + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        + body
    )


def domain_allowed(domain: str, allowed: set[str]) -> bool:
    """Whether an allowlist (``*`` allows everything) covers *domain*."""
    if "*" in allowed:
        return True
    domain = domain.lower()
    return any(domain_matches(domain, p.lower()) for p in allowed)


def domain_matches(domain: str, pattern: str) -> bool:
    """Check if *domain* matches *pattern*.

    Exact match: ``"example.com"`` matches only ``"example.com"``.
    Wildcard:    ``"*.example.com"`` matches ``"sub.example.com"`` and
                 ``"a.b.example.com"`` but **not** ``"example.com"`` itself.
    """
    if pattern.startswith("*."):
        suffix = pattern[1:]  # ".example.com"
        return domain.endswith(suffix) and domain != suffix.lstrip(".")
    return domain == pattern


class ProxyServer:
    """Async HTTP forward-proxy that lets through only domains approved for the running exec.

    Supports plain HTTP forwarding and HTTPS via CONNECT tunnelling.
    No MITM -- domain-level control only.
    """

    def __init__(
        self,
        verify_session_token: Callable[[str, str], bool],
        verify_pre_session_token: Callable[[str, str], bool],
        get_allowed_domains: Callable[[str], set[str]],
        attach_sandbox_call: Callable[[str], contextlib.AbstractContextManager[None]],
        request_approval: Callable[[str, str], Awaitable[BoundaryEvaluation]] | None = None,
        notify_domain_access: Callable[[str, str, bool, str | None], None] | None = None,
        destinations: DestinationPolicy = _NO_EXCEPTIONS,
        builder_cache_url: str | None = None,
        host: str = "0.0.0.0",
        port: int = 3128,
    ) -> None:
        self._verify_session_token = verify_session_token
        # A hot sandbox's token before any session exists (sandbox/hot.py): it reaches the builder cache only.
        self._verify_pre_session_token = verify_pre_session_token
        self._get_domains = get_allowed_domains
        # The proxy serves the sandbox outside the turn's task, so its spans need the session's turn attached.
        self._attach_sandbox_call = attach_sandbox_call
        self._request_approval = request_approval
        self._notify_domain_access = notify_domain_access
        self._destinations = destinations
        # The one internal destination every sandbox reaches without a decision: read-only and fixed.
        self._builder_cache = urlsplit(builder_cache_url) if builder_cache_url else None
        self._host = host
        self._port = port
        self._server: asyncio.Server | None = None
        # Build once: create_default_context() reads + parses the system CA
        # bundle from disk, which blocks the event loop. Reused for all
        # HTTPS-forward requests instead of per-request.
        self._tls_context = ssl.create_default_context()

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_client,
            self._host,
            self._port,
        )
        logger.info(f"Proxy server listening on {self._host}:{self._port}")

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            logger.info("Proxy server stopped")

    # ------------------------------------------------------------------

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        peer = writer.get_extra_info("peername")
        client_ip = peer[0] if peer else "unknown"

        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=30)
            if not request_line:
                return

            line = request_line.decode("latin-1", errors="replace").strip()
            parts = line.split()
            if len(parts) < 3:
                writer.write(_BAD_REQUEST)
                await writer.drain()
                return

            # Read all headers so we can extract Proxy-Authorization
            raw_headers: list[bytes] = []
            proxy_auth: tuple[str, str] | None = None
            while True:
                hdr = await asyncio.wait_for(reader.readline(), timeout=10)
                if hdr in (b"\r\n", b"\n", b""):
                    break
                raw_headers.append(hdr)
                if hdr.lower().startswith(b"proxy-authorization:"):
                    proxy_auth = self._extract_basic_credentials(hdr)

            session_id: str | None = None
            pre_session = False
            if proxy_auth:
                sid, token = proxy_auth
                # Pre-session tokens live in memory, so they go first: a hot sandbox's prefetch sends bursts of
                # requests, and each would otherwise miss the session tokens and look its pool id up in the DB,
                # in the thread pool that live sessions' requests wait for too.
                if self._verify_pre_session_token(sid, token):
                    session_id, pre_session = sid, True
                # verify_session_token may hit the DB (sync) on cache miss;
                # run off-loop so a pool checkout can't stall the event loop.
                elif await asyncio.to_thread(self._verify_session_token, sid, token):
                    session_id = sid
            if session_id is None:
                if proxy_auth:
                    logger.warning(f"Proxy: invalid token from {client_ip}, rejecting")
                    writer.write(_FORBIDDEN_RESPONSE)
                else:
                    logger.debug(f"Proxy: no credentials from {client_ip}, sending 407 challenge")
                    writer.write(_PROXY_AUTH_REQUIRED)
                await writer.drain()
                return

            method = parts[0].upper()
            url = parts[1]

            if pre_session:
                await self._handle_pre_session(reader, writer, session_id, method, url, parts[2], raw_headers)
            elif method == "CONNECT":
                await self._handle_connect(reader, writer, session_id, client_ip, url)
            else:
                await self._handle_http(
                    reader,
                    writer,
                    session_id,
                    client_ip,
                    method,
                    url,
                    parts[2],
                    raw_headers,
                )
        except TimeoutError:
            logger.debug(f"Proxy: timeout reading from {client_ip}")
        except (ConnectionError, BrokenPipeError):
            pass
        except Exception as exc:
            logger.debug(f"Proxy: error handling {client_ip}: {exc}")
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    @staticmethod
    def _extract_basic_credentials(header_line: bytes) -> tuple[str, str] | None:
        """Extract ``(session_id, token)`` from a ``Proxy-Authorization: Basic ...`` header."""
        try:
            _, value = header_line.split(b":", 1)
            scheme, _, encoded = value.strip().partition(b" ")
            if scheme.lower() != b"basic":
                return None
            decoded = base64.b64decode(encoded).decode()
            username, _, password = decoded.partition(":")
            if not username or not password:
                return None
            return username, password
        except Exception:
            return None

    async def _handle_pre_session(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        sandbox_id: str,
        method: str,
        url: str,
        http_version: str,
        raw_headers: list[bytes],
    ) -> None:
        """A hot sandbox before its session: the builder cache and nothing else.

        There is no session to ask for approval and no sentinel to review a domain, so only the one destination
        that needs no decision is reachable: what the prefetch substitutes from.
        """
        if method != "CONNECT":
            domain, _, path = self._parse_absolute_url(url)
            if domain == CACHE_HOST:
                await self._handle_cache(reader, writer, sandbox_id, method, path, http_version, raw_headers)
                return
        logger.warning(f"Proxy: pre-session request refused: {method} {url} (sandbox={sandbox_id})")
        writer.write(_denied_response(f"Before its session starts, a sandbox reaches only {CACHE_HOST}."))
        await writer.drain()

    # ------------------------------------------------------------------
    # CONNECT (HTTPS tunnelling)
    # ------------------------------------------------------------------

    async def _handle_connect(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        session_id: str,
        client_ip: str,
        target: str,
    ) -> None:
        domain, port = self._parse_host_port(target, default_port=443)
        if domain == CACHE_HOST:
            writer.write(_denied_response(f"{CACHE_HOST} is reached with plain HTTP through the proxy, not CONNECT."))
            await writer.drain()
            return
        if ip_literal(domain) is not None and await self._checked_addresses(writer, session_id, domain, port) is None:
            return
        evaluation = await self._authorize_domain(session_id, domain)
        if not evaluation.allowed:
            logger.warning(f"Proxy CONNECT denied: {domain} (session={session_id}, ip={client_ip})")
            writer.write(_denied_response(evaluation.rejection))
            await writer.drain()
            return
        addresses = await self._checked_addresses(writer, session_id, domain, port)
        if addresses is None:
            return

        try:
            remote_reader, remote_writer = await self._open_remote(addresses, port)
        except Exception as exc:
            logger.debug(f"Proxy CONNECT: cannot reach {domain}:{port} — {exc}")
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            await writer.drain()
            return

        logger.info(f"Proxy CONNECT allowed: {domain}:{port} (session={session_id})")
        writer.write(_CONNECT_OK)
        await writer.drain()

        await self._relay(reader, writer, remote_reader, remote_writer)

    # ------------------------------------------------------------------
    # Plain HTTP forwarding
    # ------------------------------------------------------------------

    async def _handle_http(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        session_id: str,
        client_ip: str,
        method: str,
        url: str,
        http_version: str,
        raw_headers: list[bytes],
    ) -> None:
        use_tls = url.lower().startswith("https://")
        domain, port, path = self._parse_absolute_url(url)
        if not domain:
            writer.write(_BAD_REQUEST)
            await writer.drain()
            return

        if domain == CACHE_HOST:
            await self._handle_cache(reader, writer, session_id, method, path, http_version, raw_headers)
            return
        if ip_literal(domain) is not None and await self._checked_addresses(writer, session_id, domain, port) is None:
            return
        evaluation = await self._authorize_domain(session_id, domain)
        if not evaluation.allowed:
            logger.warning(f"Proxy HTTP denied: {method} {domain}{path} (session={session_id}, ip={client_ip})")
            writer.write(_denied_response(evaluation.rejection))
            await writer.drain()
            return
        addresses = await self._checked_addresses(writer, session_id, domain, port)
        if addresses is None:
            return

        # The name, not the address, is what the certificate must match.
        tls: dict[str, Any] = {"ssl": self._tls_context, "server_hostname": domain} if use_tls else {}
        logger.info(f"Proxy HTTP allowed: {method} {domain}{path} (session={session_id})")
        await self._forward(
            reader, writer, lambda: self._open_remote(addresses, port, **tls), method, path, http_version, raw_headers
        )

    async def _handle_cache(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        session_id: str,
        method: str,
        path: str,
        http_version: str,
        raw_headers: list[bytes],
    ) -> None:
        """Forward a binary cache request to the builder's cache: no decision, no destination check.

        Only reads of the cache info, narinfos and NARs pass, so the mapping cannot reach anything
        else on the builder, and every other substituter still goes through the domain decision.
        """
        cache = self._builder_cache
        if cache is None or cache.hostname is None:
            rejection = f"No builder cache is configured, so {CACHE_HOST} is unavailable."
        elif method not in ("GET", "HEAD") or not cache_path_allowed(path.split("?", 1)[0]):
            rejection = f"{CACHE_HOST} serves only reads of nix-cache-info, narinfos and NARs."
        else:
            hostname = cache.hostname
            port = cache.port or (443 if cache.scheme == "https" else 80)
            tls: dict[str, Any] = (
                {"ssl": self._tls_context, "server_hostname": hostname} if cache.scheme == "https" else {}
            )
            logger.debug(f"Proxy cache: {method} {path} (session={session_id})")
            await self._forward(
                reader,
                writer,
                lambda: asyncio.wait_for(asyncio.open_connection(hostname, port, **tls), timeout=30),
                method,
                cache.path.rstrip("/") + path,
                http_version,
                raw_headers,
                host=cache.netloc,
            )
            return
        logger.warning(f"Proxy cache refused: {method} {path} (session={session_id}): {rejection}")
        writer.write(_denied_response(rejection))
        await writer.drain()

    async def _forward(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        connect: Callable[[], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]],
        method: str,
        path: str,
        http_version: str,
        raw_headers: list[bytes],
        host: str | None = None,
    ) -> None:
        """Send the request to the remote *connect* opens and stream the response back.

        *host* replaces the client's Host header when the request goes elsewhere than it names.
        """
        # Filter out proxy-specific and hop-by-hop headers, then find content-length.
        # Drop any existing Connection header — we will inject "Connection: close"
        # so the server closes the TCP connection after sending its response.
        # Without this, HTTP/1.1 keep-alive causes remote_reader.read() to block
        # until the server's idle timeout (potentially tens of seconds).
        headers: list[bytes] = []
        content_length = 0
        for hdr in raw_headers:
            lower = hdr.lower()
            if lower.startswith(b"proxy-") or lower.startswith(b"connection:"):
                continue
            if host is not None and lower.startswith(b"host:"):
                continue
            if lower.startswith(b"content-length:"):
                content_length = int(hdr.split(b":", 1)[1].strip())
            headers.append(hdr)
        if host is not None:
            headers.append(f"Host: {host}\r\n".encode())
        headers.append(b"Connection: close\r\n")

        body = b""
        if content_length > 0:
            body = await asyncio.wait_for(reader.readexactly(content_length), timeout=30)

        try:
            remote_reader, remote_writer = await connect()
        except Exception as exc:
            logger.debug(f"Proxy HTTP: cannot reach the remote for {path} — {exc}")
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            await writer.drain()
            return

        # Rebuild request with relative path
        request_line = f"{method} {path} {http_version}\r\n".encode()
        remote_writer.write(request_line)
        for h in headers:
            remote_writer.write(h)
        remote_writer.write(b"\r\n")
        if body:
            remote_writer.write(body)
        await remote_writer.drain()

        # Stream response back
        try:
            while True:
                chunk = await asyncio.wait_for(remote_reader.read(_RELAY_BUF), timeout=60)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        except (ConnectionError, TimeoutError):
            pass
        finally:
            remote_writer.close()

    # ------------------------------------------------------------------
    # Destination check and connection to the checked addresses
    # ------------------------------------------------------------------

    async def _checked_addresses(
        self, writer: asyncio.StreamWriter, session_id: str, domain: str, port: int
    ) -> list[str] | None:
        """Resolve *domain* and check its addresses; answer the client and return None when refused.

        An IP literal is checked before the domain decision, so the sentinel is never asked about an
        internal address. A name is resolved only after its decision: resolving first would let any
        sandbox send data out as DNS queries for names nobody approved.
        """
        try:
            return await self._destinations.resolve(domain, port)
        except DestinationRefusedError as exc:
            logger.warning(f"Proxy refused internal destination {domain}:{port} (session={session_id}): {exc}")
            if self._notify_domain_access:
                # The denial's row belongs under the exec that asked, like a reviewed domain's.
                with self._attach_sandbox_call(session_id):
                    self._notify_domain_access(session_id, domain, False, str(exc))
            writer.write(_denied_response(str(exc)))
        except OSError as exc:
            logger.debug(f"Proxy: cannot resolve {domain} — {exc}")
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
        await writer.drain()
        return None

    @staticmethod
    async def _open_remote(
        addresses: list[str], port: int, **kwargs: Any
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Connect to the first reachable of the already checked *addresses*."""
        error: Exception | None = None
        for address in addresses:
            try:
                return await asyncio.wait_for(asyncio.open_connection(address, port, **kwargs), timeout=30)
            except (OSError, TimeoutError) as exc:
                error = exc
        assert error is not None, "resolve() returns at least one address"
        raise error

    # ------------------------------------------------------------------
    # Bidirectional relay for CONNECT tunnels
    # ------------------------------------------------------------------

    @staticmethod
    async def _relay(
        c_reader: asyncio.StreamReader,
        c_writer: asyncio.StreamWriter,
        r_reader: asyncio.StreamReader,
        r_writer: asyncio.StreamWriter,
    ) -> None:
        async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while True:
                    data = await src.read(_RELAY_BUF)
                    if not data:
                        break
                    dst.write(data)
                    await dst.drain()
            except (ConnectionError, BrokenPipeError, asyncio.CancelledError):
                pass

        t1 = asyncio.create_task(_pipe(c_reader, r_writer))
        t2 = asyncio.create_task(_pipe(r_reader, c_writer))
        try:
            await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            t1.cancel()
            t2.cancel()
            for t in (t1, t2):
                with contextlib.suppress(asyncio.CancelledError):
                    await t
            for w in (r_writer, c_writer):
                with contextlib.suppress(Exception):
                    w.close()

    # ------------------------------------------------------------------
    # Domain authorization (allowlist check + optional approval request)
    # ------------------------------------------------------------------

    async def _authorize_domain(self, session_id: str, domain: str) -> BoundaryEvaluation:
        with self._attach_sandbox_call(session_id), span("domain", domain, domain=domain) as check:
            evaluation = await self._decide_domain(session_id, domain)
            check.attrs["allowed"] = evaluation.allowed
        return evaluation

    async def _decide_domain(self, session_id: str, domain: str) -> BoundaryEvaluation:
        """Decide whether *session_id* may reach *domain*.

        If the domain is not in the allowlist and a ``request_approval``
        callback is configured, the connection is suspended until the
        sentinel or the user decides (the callback is responsible for
        updating the allowlist on approval).  Without a callback, unknown
        domains are denied immediately.
        """
        if self._is_allowed(session_id, domain):
            if self._notify_domain_access:
                self._notify_domain_access(session_id, domain, True, None)
            return BoundaryEvaluation(allowed=True, rejection="")
        if self._request_approval is None:
            if self._notify_domain_access:
                self._notify_domain_access(session_id, domain, False, None)
            return _NO_APPROVAL_PATH
        logger.info(f"Proxy: suspending connection to {domain} (session={session_id}), requesting approval")
        # request_approval notifies for sentinel/user outcomes itself; the cases above notify here.
        return await self._request_approval(session_id, domain)

    def _is_allowed(self, session_id: str, domain: str) -> bool:
        return domain_allowed(domain, self._get_domains(session_id))

    # ------------------------------------------------------------------
    # URL / host parsing helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_host_port(target: str, default_port: int = 443) -> tuple[str, int]:
        # urlsplit handles bracketed IPv6 literals such as [::1]:443.
        parsed = urlsplit(f"//{target}")
        try:
            port = parsed.port or default_port
        except ValueError:
            port = default_port
        return parsed.hostname or target, port

    @staticmethod
    def _parse_absolute_url(url: str) -> tuple[str, int, str]:
        """Parse ``http(s)://host:port/path`` -> ``(host, port, path)``.

        Returns ``("", 0, "")`` when the URL is not absolute.
        """
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return "", 0, ""

        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        return parsed.hostname, port, path

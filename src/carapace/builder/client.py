"""The Carapace server's side of the builder API."""

from __future__ import annotations

import platform
from urllib.parse import quote, urlsplit

import httpx

from ..models.user import UserGitConfig
from .models import (
    CACHE_HOST,
    BuilderInfo,
    BuildResult,
    CatalogResult,
    FetchCredential,
    Roots,
    SkillInstall,
    SkillUninstall,
    UpdatedLocks,
)
from .skill_dir import relative_parts


class BuilderSystemMismatchError(RuntimeError):
    pass


class BuilderUnavailableError(RuntimeError):
    pass


def sandbox_system() -> str:
    """The Nix system of this host's sandboxes: always Linux, on the server's CPU architecture.

    Builder and sandboxes must share one architecture (#548). The server cannot see a pod's node
    up front, so its own CPU stands in, which also holds for Docker Desktop on a Mac.
    """
    machine = platform.machine().lower()
    cpu = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    return f"{cpu}-linux"


def knowledge_remote_credential(git: UserGitConfig) -> FetchCredential | None:
    """The knowledge remote's token, for fetching skill inputs from the remote's host over HTTPS.

    Sharing goes through the forge's access control: whatever that token can read, the user's skills can use.
    """
    remote = urlsplit(git.remote)
    if git.token is None or remote.scheme != "https" or remote.hostname is None:
        return None
    host = remote.hostname if remote.port is None else f"{remote.hostname}:{remote.port}"
    return FetchCredential(host=host, token=git.token)


def _credential_form(credential: FetchCredential | None) -> dict[str, str]:
    """The credential as a form field next to the archive: in the URL it would end up in access logs."""
    return {} if credential is None else {"fetch_credential": credential.model_dump_json()}


class BuilderClient:
    def __init__(self, url: str, token: str, timeout_seconds: float) -> None:
        self._client = httpx.AsyncClient(
            base_url=url, headers={"Authorization": f"Bearer {token}"}, timeout=timeout_seconds
        )
        # A build's answer waits for its turn among the builder's capped builds and then for the build, which
        # the builder times out itself: reading it has no deadline, connecting and sending keep theirs.
        self._build_timeout = httpx.Timeout(timeout_seconds, read=None)
        self._info: BuilderInfo | None = None

    async def check_system(self) -> BuilderInfo:
        """Fetch `/info`; raise if the builder builds for another system than the sandboxes run on."""
        response = await self._client.get("/info")
        response.raise_for_status()
        info = BuilderInfo.model_validate(response.json())
        expected = sandbox_system()
        if info.system != expected:
            raise BuilderSystemMismatchError(f"The builder builds for {info.system}, but sandboxes run on {expected}")
        self._info = info
        return info

    async def _ensure_system(self) -> None:
        if self._info is None:
            await self.check_system()

    async def sandbox_nix_config(self) -> str:
        """`NIX_CONFIG` for a new sandbox: the builder's cache as the only substituter.

        Fetches the keys on every call, so a builder with a new key (a wiped volume) is picked up.
        A builder that does not answer fails the sandbox start: falling back to another substituter
        would quietly put every download behind the domain gate.
        """
        try:
            info = await self.check_system()
        except httpx.HTTPError as exc:
            raise BuilderUnavailableError(
                f"The skill builder is configured but unreachable ({exc}); sandboxes need its cache keys"
            ) from exc
        return "\n".join(
            [
                f"substituters = http://{CACHE_HOST}",
                f"trusted-public-keys = {' '.join(info.cache_public_keys)}",
                # Serial substitution waits on every path's round trip and on the builder reading it from
                # disk; parallel jobs overlap that with unpacking. 8 is as fast as 16 on one CPU and peaks
                # around 150 MiB of anonymous memory, well under even a 512Mi sandbox limit (#750).
                "max-substitution-jobs = 8",
                # Nix otherwise remembers a missing path for an hour, past the build that adds it.
                "narinfo-cache-negative-ttl = 30",
            ]
        )

    async def get(self, key: str) -> BuildResult | None:
        await self._ensure_system()
        response = await self._client.get(f"/builds/{key}")
        if response.status_code == httpx.codes.NOT_FOUND:
            return None
        response.raise_for_status()
        return BuildResult.model_validate(response.json())

    async def build(
        self, key: str, skill: str, archive: bytes, credential: FetchCredential | None, *, retry: bool = False
    ) -> BuildResult:
        """Build *skill* of a skills directory archive (`git archive` of its tree). Blocks until the build ends.

        A stored result is returned as it is, unless it is a failure and *retry* is set. Builds can queue and
        take minutes; callers must not hold up a push or a session on this. Cancelling the call closes the
        request, and the builder drops the build if it has not started yet.
        """
        await self._ensure_system()
        response = await self._client.put(
            f"/builds/{key}",
            params={"skill": skill, "retry": retry},
            files={"archive": archive},
            data=_credential_form(credential),
            timeout=self._build_timeout,
        )
        response.raise_for_status()
        return BuildResult.model_validate(response.json())

    async def check_updates(
        self, archive: bytes, inputs: list[str], credential: FetchCredential | None
    ) -> UpdatedLocks:
        """The lock each input of a skills directory archive would get from `nix flake update <input>`.

        Fetches from every upstream, so it takes as long as they do; callers run it in the background.
        """
        await self._ensure_system()
        response = await self._client.post(
            "/updates", params={"input": inputs}, files={"archive": archive}, data=_credential_form(credential)
        )
        response.raise_for_status()
        return UpdatedLocks.model_validate(response.json())

    async def install(self, archive: bytes, skill: str, ref: str, credential: FetchCredential | None) -> SkillInstall:
        """A dry run of listing the flake *ref* as *skill* in a skills directory archive; fetches it, so it takes as
        long as its host does."""
        await self._ensure_system()
        response = await self._client.post(
            "/install",
            params={"skill": skill, "ref": ref},
            files={"archive": archive},
            data=_credential_form(credential),
        )
        response.raise_for_status()
        return SkillInstall.model_validate(response.json())

    async def uninstall(self, archive: bytes, skill: str, credential: FetchCredential | None) -> SkillUninstall:
        """A dry run of removing *skill* from a skills directory archive."""
        await self._ensure_system()
        response = await self._client.post(
            "/uninstall", params={"skill": skill}, files={"archive": archive}, data=_credential_form(credential)
        )
        response.raise_for_status()
        return SkillUninstall.model_validate(response.json())

    async def catalog(self, ref: str, known: str | None, credential: FetchCredential | None) -> CatalogResult:
        """The skills of the catalog *ref*; evaluated unless *known* is still its locked URL. Fetches, so it takes as
        long as its host does."""
        await self._ensure_system()
        params = {"ref": ref} | ({"known": known} if known else {})
        response = await self._client.post("/catalog", params=params, data=_credential_form(credential))
        response.raise_for_status()
        return CatalogResult.model_validate(response.json())

    async def skill_file(self, key: str, path: str) -> bytes | None:
        """A file of the skill directory of *key*'s build; None when it has no such file.

        Raises ``SkillFileError`` for a path outside the directory: the URL would resolve its `..` away.
        """
        quoted = "/".join(quote(part, safe="") for part in relative_parts(path))
        await self._ensure_system()
        response = await self._client.get(f"/builds/{key}/files/{quoted}")
        if response.status_code == httpx.codes.NOT_FOUND:
            return None
        response.raise_for_status()
        return response.content

    async def put_roots(self, keys: list[str]) -> None:
        """Tell the builder which build keys the current heads reference; the rest may be collected."""
        response = await self._client.put("/roots", json=Roots(keys=keys).model_dump())
        response.raise_for_status()

    async def aclose(self) -> None:
        await self._client.aclose()

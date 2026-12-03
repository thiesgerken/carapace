"""The credential registry keeps backend reads for a short TTL, so a skill's every start does not wait for the vault."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from carapace.credentials.protocol import VaultBackend
from carapace.credentials.registry import CredentialRegistry, build_credential_registry
from carapace.models.credentials import CredentialMetadata, CredentialsConfig, CredentialValueKind

TTL = CredentialsConfig().cache_ttl_seconds


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Vault:
    """A backend whose secrets change underneath the registry, counting every read."""

    supported_kinds: frozenset[CredentialValueKind] = frozenset(("password", "json"))

    def __init__(self) -> None:
        self.secrets = {"token": "first"}
        self.reads = 0
        self.hold: asyncio.Event | None = None

    async def fetch(self, identifier: str, kind: CredentialValueKind = "password") -> str:
        self.reads += 1
        value = self.secrets[identifier]
        if self.hold is not None:
            await self.hold.wait()
        return value if kind == "password" else f'{{"value":"{value}"}}'

    async def write(self, identifier: str, value: str) -> None:
        self.secrets[identifier] = value

    async def fetch_metadata(self, identifier: str) -> CredentialMetadata:
        self.reads += 1
        if self.hold is not None:
            await self.hold.wait()
        return CredentialMetadata(vault_path=f"dev/{identifier}", name=identifier)


def _registry(clock: _Clock) -> tuple[CredentialRegistry, _Vault]:
    vault = _Vault()
    registry = CredentialRegistry(cache_ttl_seconds=TTL, clock=clock)
    registry.register("dev", cast(VaultBackend, vault))
    return registry, vault


@pytest.mark.asyncio
async def test_a_value_read_within_the_ttl_comes_from_memory_and_a_later_one_from_the_vault() -> None:
    clock = _Clock()
    registry, vault = _registry(clock)

    assert await registry.fetch("dev/token") == "first"
    vault.secrets["token"] = "second"
    clock.now += TTL - 1

    assert await registry.fetch("dev/token") == "first"
    assert vault.reads == 1

    clock.now += 1

    assert await registry.fetch("dev/token") == "second"
    assert vault.reads == 2


@pytest.mark.asyncio
async def test_metadata_and_each_value_kind_are_cached_on_their_own() -> None:
    registry, vault = _registry(_Clock())

    await registry.fetch("dev/token")
    await registry.fetch("dev/token", "json")
    await registry.fetch_metadata("dev/token")
    await registry.fetch_metadata("dev/token")
    await registry.fetch("dev/token", "json")

    assert vault.reads == 3


@pytest.mark.asyncio
async def test_a_write_drops_the_cached_value() -> None:
    registry, _ = _registry(_Clock())
    assert await registry.fetch("dev/token") == "first"

    await registry.write("dev/token", "rotated")

    assert await registry.fetch("dev/token") == "rotated"


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["value", "metadata"])
async def test_a_read_in_flight_across_a_write_is_not_kept(read: str) -> None:
    registry, vault = _registry(_Clock())

    async def fetch() -> object:
        return await (registry.fetch("dev/token") if read == "value" else registry.fetch_metadata("dev/token"))

    hold = vault.hold = asyncio.Event()
    stale_read = asyncio.create_task(fetch())
    await asyncio.sleep(0)
    vault.hold = None

    await registry.write("dev/token", "rotated")
    hold.set()
    await stale_read
    await fetch()

    assert vault.reads == 2


@pytest.mark.asyncio
async def test_a_failed_read_is_not_cached() -> None:
    registry, vault = _registry(_Clock())
    with pytest.raises(KeyError):
        await registry.fetch("dev/later")

    vault.secrets["later"] = "now there"

    assert await registry.fetch("dev/later") == "now there"


@pytest.mark.asyncio
async def test_expired_values_leave_memory_on_the_next_read() -> None:
    clock = _Clock()
    registry, _ = _registry(clock)
    await registry.fetch("dev/token")
    clock.now += TTL

    await registry.fetch("dev/token", "json")

    assert ("dev/token", "password") not in registry._values


@pytest.mark.asyncio
async def test_a_ttl_of_zero_reads_the_vault_every_time(tmp_path: Path) -> None:
    registry = await build_credential_registry(CredentialsConfig(cache_ttl_seconds=0), tmp_path)
    vault = _Vault()
    registry.register("dev", cast(VaultBackend, vault))

    await registry.fetch("dev/token")
    await registry.fetch("dev/token")

    assert vault.reads == 2


def test_a_negative_ttl_is_rejected() -> None:
    with pytest.raises(ValidationError):
        CredentialsConfig(cache_ttl_seconds=-1)

"""Tests for credential models, file backend, exposure filter, and registry."""

import json
from pathlib import Path

import httpx
import pytest

from carapace.credentials import (
    BitwardenBackend,
    CredentialBackendError,
    CredentialRegistry,
    FileVaultBackend,
    VaultBackend,
    build_credential_registry,
    is_exposed,
)
from carapace.credentials.protocol import UnsupportedCredentialValueKindError
from carapace.credentials.registry import FILE_CREDENTIAL_BACKEND_ENV, file_credential_backend_allowed_from_env
from carapace.models.credentials import (
    BasicAuthConfig,
    BitwardenCredentialBackendConfig,
    CredentialEntry,
    CredentialMetadata,
    CredentialsConfig,
    CredentialValueKind,
    FileCredentialBackendConfig,
)
from tests.fake_bitwarden import FakeBitwardenClient, FakeResponse

# ---------------------------------------------------------------------------
# Model tests
# ---------------------------------------------------------------------------


def test_credential_metadata_defaults():
    meta = CredentialMetadata(vault_path="dev/gmail", name="Gmail")
    assert meta.vault_path == "dev/gmail"
    assert meta.name == "Gmail"
    assert meta.description == ""


def test_bitwarden_backend_basic_auth_requires_password() -> None:
    cfg = BitwardenCredentialBackendConfig(basic_auth=BasicAuthConfig(username="carapace"))

    with pytest.raises(ValueError, match=r"basic_auth\.password"):
        BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=cfg)


def test_bitwarden_backend_configures_basic_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class FakeAsyncClient:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    monkeypatch.setattr("carapace.credentials.bitwarden.httpx.AsyncClient", FakeAsyncClient)
    cfg = BitwardenCredentialBackendConfig(
        basic_auth=BasicAuthConfig(username="carapace", password="proxy-password"),
    )

    BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=cfg)

    assert isinstance(captured["auth"], httpx.BasicAuth)


def test_file_backend_env_switch_defaults_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FILE_CREDENTIAL_BACKEND_ENV, raising=False)
    assert file_credential_backend_allowed_from_env() is False


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on"])
def test_file_backend_env_switch_accepts_true_values(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(FILE_CREDENTIAL_BACKEND_ENV, value)
    assert file_credential_backend_allowed_from_env() is True


@pytest.mark.parametrize("value", ["", "0", "false", "FALSE", "no", "off"])
def test_file_backend_env_switch_accepts_false_values(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(FILE_CREDENTIAL_BACKEND_ENV, value)
    assert file_credential_backend_allowed_from_env() is False


def test_file_backend_env_switch_rejects_invalid_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FILE_CREDENTIAL_BACKEND_ENV, "sometimes")
    with pytest.raises(ValueError, match=FILE_CREDENTIAL_BACKEND_ENV):
        file_credential_backend_allowed_from_env()


def test_credential_metadata_with_description():
    meta = CredentialMetadata(vault_path="personal/abc-123", name="SSH key", description="Deploy key for prod")
    assert meta.description == "Deploy key for prod"


def test_vault_backend_is_protocol():
    assert isinstance(VaultBackend, type)


# ---------------------------------------------------------------------------
# Exposure filter tests
# ---------------------------------------------------------------------------


def test_exposed_no_rules():
    cfg = FileCredentialBackendConfig()
    assert is_exposed("anything", cfg) is True


def test_exposed_allowlist_hit():
    cfg = FileCredentialBackendConfig(expose=["gmail", "ssh"])
    assert is_exposed("gmail", cfg) is True


def test_exposed_allowlist_miss():
    cfg = FileCredentialBackendConfig(expose=["gmail", "ssh"])
    assert is_exposed("banking", cfg) is False


def test_exposed_blocklist_hit():
    cfg = FileCredentialBackendConfig(hide=["banking"])
    assert is_exposed("banking", cfg) is False


def test_exposed_blocklist_miss():
    cfg = FileCredentialBackendConfig(hide=["banking"])
    assert is_exposed("gmail", cfg) is True


# ---------------------------------------------------------------------------
# FileVaultBackend tests
# ---------------------------------------------------------------------------


def _write_env(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "secrets.env"
    p.write_text(content)
    return p


@pytest.fixture()
def file_backend(tmp_path: Path) -> FileVaultBackend:
    env = _write_env(
        tmp_path,
        "gmail=myapppassword\ngithub-token=ghp_xxx\n# comment\n\nssh-key=secretkey\n",
    )
    return FileVaultBackend(name="dev", path=env, cfg=FileCredentialBackendConfig())


@pytest.mark.asyncio
async def test_file_fetch(file_backend: FileVaultBackend) -> None:
    assert await file_backend.fetch("gmail") == "myapppassword"


@pytest.mark.asyncio
async def test_file_fetch_missing(file_backend: FileVaultBackend) -> None:
    with pytest.raises(KeyError):
        await file_backend.fetch("nonexistent")


@pytest.mark.asyncio
async def test_file_fetch_rejects_login(file_backend: FileVaultBackend) -> None:
    with pytest.raises(UnsupportedCredentialValueKindError):
        await file_backend.fetch("gmail", "login")


@pytest.mark.asyncio
async def test_file_fetch_json(file_backend: FileVaultBackend) -> None:
    assert await file_backend.fetch("gmail", "json") == '{"id":"gmail","name":"gmail","value":"myapppassword"}'


@pytest.mark.asyncio
async def test_file_fetch_metadata(file_backend: FileVaultBackend) -> None:
    meta = await file_backend.fetch_metadata("gmail")
    assert meta.vault_path == "dev/gmail"
    assert meta.name == "gmail"


@pytest.mark.asyncio
async def test_file_list_all(file_backend: FileVaultBackend) -> None:
    items = await file_backend.search()
    assert len(items) == 3
    paths = {i.vault_path for i in items}
    assert paths == {"dev/gmail", "dev/github-token", "dev/ssh-key"}


@pytest.mark.asyncio
async def test_file_list_with_query(file_backend: FileVaultBackend) -> None:
    items = await file_backend.search("git")
    assert len(items) == 1
    assert items[0].vault_path == "dev/github-token"


@pytest.mark.asyncio
async def test_file_list_case_insensitive(file_backend: FileVaultBackend) -> None:
    items = await file_backend.search("GMAIL")
    assert len(items) == 1


@pytest.mark.asyncio
async def test_file_exposure_filter_hides_from_list(tmp_path: Path) -> None:
    env = _write_env(tmp_path, "gmail=pw\nbanking=secret\n")
    backend = FileVaultBackend(name="dev", path=env, cfg=FileCredentialBackendConfig(hide=["banking"]))
    items = await backend.search()
    assert len(items) == 1
    assert items[0].name == "gmail"


@pytest.mark.asyncio
async def test_file_exposure_filter_hides_from_fetch(tmp_path: Path) -> None:
    env = _write_env(tmp_path, "gmail=pw\nbanking=secret\n")
    backend = FileVaultBackend(name="dev", path=env, cfg=FileCredentialBackendConfig(hide=["banking"]))
    with pytest.raises(KeyError):
        await backend.fetch("banking")


@pytest.mark.asyncio
async def test_file_allowlist_restricts_list(tmp_path: Path) -> None:
    env = _write_env(tmp_path, "gmail=pw\nbanking=secret\nssh=key\n")
    backend = FileVaultBackend(name="dev", path=env, cfg=FileCredentialBackendConfig(expose=["gmail"]))
    items = await backend.search()
    assert len(items) == 1
    assert items[0].name == "gmail"


def test_file_missing_file(tmp_path: Path) -> None:
    backend = FileVaultBackend(name="dev", path=tmp_path / "missing.env", cfg=FileCredentialBackendConfig())
    # Should not crash, just have no secrets
    assert backend._secrets == {}


def test_file_comments_and_blanks(tmp_path: Path) -> None:
    env = _write_env(tmp_path, "# header\n\nkey=value\n  \n# trailing")
    backend = FileVaultBackend(name="dev", path=env, cfg=FileCredentialBackendConfig())
    assert "key" in backend._secrets
    assert len(backend._secrets) == 1


# ---------------------------------------------------------------------------
# FileVaultBackend YAML tests
# ---------------------------------------------------------------------------


def _write_yaml(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "secrets.yaml"
    p.write_text(content)
    return p


@pytest.fixture()
def yaml_backend(tmp_path: Path) -> FileVaultBackend:
    path = _write_yaml(
        tmp_path,
        "- id: gmail\n  name: Gmail App Password\n  value: myapppassword\n"
        "- id: github-token\n  name: GitHub API Token\n  value: ghp_xxx\n"
        "- id: ssh-key\n  value: secretkey\n",
    )
    return FileVaultBackend(name="dev", path=path, cfg=FileCredentialBackendConfig())


@pytest.mark.asyncio
async def test_yaml_fetch(yaml_backend: FileVaultBackend) -> None:
    assert await yaml_backend.fetch("gmail") == "myapppassword"


@pytest.mark.asyncio
async def test_yaml_fetch_missing(yaml_backend: FileVaultBackend) -> None:
    with pytest.raises(KeyError):
        await yaml_backend.fetch("nonexistent")


@pytest.mark.asyncio
async def test_yaml_fetch_metadata_with_name(yaml_backend: FileVaultBackend) -> None:
    meta = await yaml_backend.fetch_metadata("gmail")
    assert meta.vault_path == "dev/gmail"
    assert meta.name == "Gmail App Password"


@pytest.mark.asyncio
async def test_yaml_fetch_metadata_without_name(yaml_backend: FileVaultBackend) -> None:
    meta = await yaml_backend.fetch_metadata("ssh-key")
    assert meta.vault_path == "dev/ssh-key"
    assert meta.name == "ssh-key"


@pytest.mark.asyncio
async def test_yaml_list_all(yaml_backend: FileVaultBackend) -> None:
    items = await yaml_backend.search()
    assert len(items) == 3
    paths = {i.vault_path for i in items}
    assert paths == {"dev/gmail", "dev/github-token", "dev/ssh-key"}
    names = {i.name for i in items}
    assert "Gmail App Password" in names
    assert "GitHub API Token" in names


@pytest.mark.asyncio
async def test_yaml_list_query_matches_name(yaml_backend: FileVaultBackend) -> None:
    items = await yaml_backend.search("Gmail")
    assert len(items) == 1
    assert items[0].name == "Gmail App Password"


@pytest.mark.asyncio
async def test_yaml_list_query_matches_id(yaml_backend: FileVaultBackend) -> None:
    items = await yaml_backend.search("github")
    assert len(items) == 1
    assert items[0].name == "GitHub API Token"


@pytest.mark.asyncio
async def test_yaml_exposure_filter(tmp_path: Path) -> None:
    path = _write_yaml(
        tmp_path,
        "- id: gmail\n  name: Gmail\n  value: pw\n- id: banking\n  name: Banking Secret\n  value: secret\n",
    )
    backend = FileVaultBackend(name="dev", path=path, cfg=FileCredentialBackendConfig(hide=["banking"]))
    items = await backend.search()
    assert len(items) == 1
    assert items[0].name == "Gmail"


def test_yaml_missing_file(tmp_path: Path) -> None:
    backend = FileVaultBackend(name="dev", path=tmp_path / "missing.yaml", cfg=FileCredentialBackendConfig())
    assert backend._secrets == {}


def test_yaml_invalid_structure(tmp_path: Path) -> None:
    path = _write_yaml(tmp_path, "key: value\n")
    backend = FileVaultBackend(name="dev", path=path, cfg=FileCredentialBackendConfig())
    assert len(backend._secrets) == 0


# ---------------------------------------------------------------------------
# CredentialRegistry tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_registry_fetch(file_backend: FileVaultBackend) -> None:
    reg = CredentialRegistry()
    reg.register("dev", file_backend)
    assert await reg.fetch("dev/gmail") == "myapppassword"


def test_registry_rejects_unsupported_kind_before_fetch(file_backend: FileVaultBackend) -> None:
    reg = CredentialRegistry()
    reg.register("dev", file_backend)

    with pytest.raises(UnsupportedCredentialValueKindError, match="does not support 'login' retrieval"):
        reg.require_supported("dev/gmail", "login")

    reg.require_supported("dev/gmail", "json")


@pytest.mark.asyncio
async def test_registry_fetch_unknown_backend() -> None:
    reg = CredentialRegistry()
    with pytest.raises(KeyError, match="Unknown credential backend"):
        await reg.fetch("unknown/key")


@pytest.mark.asyncio
async def test_registry_fetch_no_slash() -> None:
    reg = CredentialRegistry()
    with pytest.raises(KeyError, match="missing backend prefix"):
        await reg.fetch("noslash")


@pytest.mark.asyncio
async def test_registry_list_all(file_backend: FileVaultBackend) -> None:
    reg = CredentialRegistry()
    reg.register("dev", file_backend)
    items = await reg.search()
    assert len(items) == 3


@pytest.mark.asyncio
async def test_registry_list_with_query(file_backend: FileVaultBackend) -> None:
    reg = CredentialRegistry()
    reg.register("dev", file_backend)
    items = await reg.search("gmail")
    assert len(items) == 1


@pytest.mark.asyncio
async def test_registry_list_multiple_backends(tmp_path: Path) -> None:
    dir_a = tmp_path / "a"
    dir_a.mkdir()
    env1 = _write_env(dir_a, "k1=v1\n")
    dir_b = tmp_path / "b"
    dir_b.mkdir()
    env2 = _write_env(dir_b, "k2=v2\n")
    b1 = FileVaultBackend(name="a", path=env1, cfg=FileCredentialBackendConfig())
    b2 = FileVaultBackend(name="b", path=env2, cfg=FileCredentialBackendConfig())
    reg = CredentialRegistry()
    reg.register("a", b1)
    reg.register("b", b2)
    items = await reg.search()
    assert len(items) == 2
    paths = {i.vault_path for i in items}
    assert paths == {"a/k1", "b/k2"}


def test_registry_backend_names(file_backend: FileVaultBackend) -> None:
    reg = CredentialRegistry()
    reg.register("dev", file_backend)
    assert reg.backend_names == ["dev"]


# ---------------------------------------------------------------------------
# build_credential_registry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_build_registry_file_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FILE_CREDENTIAL_BACKEND_ENV, "true")
    env = _write_env(tmp_path, "token=abc\n")
    config = CredentialsConfig(
        backends={"dev": FileCredentialBackendConfig(type="file", path=str(env))},
    )
    reg = await build_credential_registry(config, tmp_path)
    assert "dev" in reg.backend_names


@pytest.mark.asyncio
async def test_build_registry_file_backend_disabled_by_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(FILE_CREDENTIAL_BACKEND_ENV, raising=False)
    config = CredentialsConfig(
        backends={"x": FileCredentialBackendConfig(type="file", path=str(tmp_path / "missing.env"))}
    )
    reg = await build_credential_registry(config, tmp_path)
    with pytest.raises(CredentialBackendError, match=f"'x'.*{FILE_CREDENTIAL_BACKEND_ENV}=true"):
        await reg.fetch("x/token")
    with pytest.raises(CredentialBackendError, match=FILE_CREDENTIAL_BACKEND_ENV):
        await reg.search()


@pytest.mark.asyncio
async def test_build_registry_file_backend_respects_server_override(tmp_path: Path) -> None:
    env = _write_env(tmp_path, "token=abc\n")
    config = CredentialsConfig(
        backends={"dev": FileCredentialBackendConfig(type="file", path=str(env))},
    )
    reg = await build_credential_registry(config, tmp_path, file_backend_allowed=False)
    with pytest.raises(CredentialBackendError, match=FILE_CREDENTIAL_BACKEND_ENV):
        await reg.write("dev/token", "changed")
    assert env.read_text() == "token=abc\n"


@pytest.mark.asyncio
async def test_disabled_file_does_not_block_other_backends(tmp_path: Path, file_backend: FileVaultBackend) -> None:
    config = CredentialsConfig(backends={"off": FileCredentialBackendConfig(path=str(tmp_path))})
    reg = await build_credential_registry(config, tmp_path, file_backend_allowed=False)
    reg.register("other", file_backend)
    assert await reg.fetch("other/github-token") == "ghp_xxx"
    with pytest.raises(CredentialBackendError, match="'off'"):
        await reg.fetch_metadata("off/github-token")


@pytest.mark.asyncio
async def test_build_registry_default_path(tmp_path: Path) -> None:
    (tmp_path / "secrets.env").write_text("k=v\n")
    config = CredentialsConfig(backends={"dev": FileCredentialBackendConfig(type="file")})
    reg = await build_credential_registry(config, tmp_path, file_backend_allowed=True)
    assert "dev" in reg.backend_names


@pytest.mark.asyncio
async def test_build_registry_relative_path_under_data_dir(tmp_path: Path) -> None:
    (tmp_path / "secrets.env").write_text("k=v\n")
    config = CredentialsConfig(
        backends={"dev": FileCredentialBackendConfig(type="file", path="secrets.env")},
    )
    reg = await build_credential_registry(config, tmp_path, file_backend_allowed=True)
    assert await reg.fetch("dev/k") == "v"


# ---------------------------------------------------------------------------
# BitwardenBackend tests
# ---------------------------------------------------------------------------


# Bitwarden item ids are UUIDs; the backend refuses anything else.
_ID_1 = "00000001-0000-4000-8000-000000000001"
_ID_2 = "00000002-0000-4000-8000-000000000002"
_BLOCKED_ID = "00000003-0000-4000-8000-000000000003"
_ALLOWED_ID = "00000004-0000-4000-8000-000000000004"
_MISSING_ID = "00000005-0000-4000-8000-000000000005"
_LOGIN_ID = "00000006-0000-4000-8000-000000000006"
_NOTE_ID = "00000007-0000-4000-8000-000000000007"
_HIDDEN_ID = "deadbeef-0000-4000-8000-000000000008"
_VISIBLE_ID = "00000009-0000-4000-8000-000000000009"


class _FailingBitwardenClient:
    def __init__(self, exc: httpx.RequestError) -> None:
        self._exc = exc

    async def get(self, path: str, params: dict[str, str] | None = None) -> FakeResponse:
        raise self._exc

    async def aclose(self) -> None:
        pass


@pytest.mark.asyncio
async def test_bitwarden_fetch_success() -> None:
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=BitwardenCredentialBackendConfig())
    backend._client = FakeBitwardenClient(  # type: ignore[assignment]
        {f"/object/password/{_ID_1}": FakeResponse(status_code=200, payload={"data": {"data": "s3cr3t"}})}
    )

    result = await backend.fetch(_ID_1)
    assert result == "s3cr3t"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "path", "payload", "expected"),
    [
        ("login", f"/object/username/{_ID_1}", {"data": {"data": "alice"}}, "alice"),
        (
            "json",
            f"/object/item/{_ID_1}",
            {"data": {"id": _ID_1, "name": "Example", "login": {"username": "alice", "password": "secret"}}},
            json.dumps(
                {"id": _ID_1, "name": "Example", "login": {"username": "alice", "password": "secret"}},
                separators=(",", ":"),
            ),
        ),
    ],
)
async def test_bitwarden_fetch_alternate_kind(
    kind: CredentialValueKind,
    path: str,
    payload: dict,
    expected: str,
) -> None:
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=BitwardenCredentialBackendConfig())
    backend._client = FakeBitwardenClient({path: FakeResponse(status_code=200, payload=payload)})  # type: ignore[assignment]

    assert await backend.fetch(_ID_1, kind) == expected


@pytest.mark.asyncio
async def test_bitwarden_fetch_unsupported_kind_raises_clear_error() -> None:
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=BitwardenCredentialBackendConfig())
    backend._client = FakeBitwardenClient(  # type: ignore[assignment]
        {f"/object/username/{_ID_1}": FakeResponse(status_code=400, payload={})}
    )

    with pytest.raises(UnsupportedCredentialValueKindError, match="does not support 'login' retrieval"):
        await backend.fetch(_ID_1, "login")


@pytest.mark.asyncio
async def test_bitwarden_fetch_http_error_raises_backend_error() -> None:
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=BitwardenCredentialBackendConfig())
    backend._client = FakeBitwardenClient(  # type: ignore[assignment]
        {f"/object/username/{_ID_1}": FakeResponse(status_code=500, payload={})}
    )

    with pytest.raises(CredentialBackendError, match=r"failed to fetch 'login' \(HTTP 500\)"):
        await backend.fetch(_ID_1, "login")


@pytest.mark.asyncio
async def test_bitwarden_fetch_missing_raises_keyerror() -> None:
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=BitwardenCredentialBackendConfig())
    backend._client = FakeBitwardenClient(  # type: ignore[assignment]
        {f"/object/password/{_MISSING_ID}": FakeResponse(status_code=404, payload={"data": {}})}
    )

    with pytest.raises(KeyError):
        await backend.fetch(_MISSING_ID)


@pytest.mark.asyncio
async def test_bitwarden_fetch_respects_expose_allowlist() -> None:
    cfg = BitwardenCredentialBackendConfig(expose=[_ALLOWED_ID])
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=cfg)
    backend._client = FakeBitwardenClient(  # type: ignore[assignment]
        {f"/object/password/{_BLOCKED_ID}": FakeResponse(status_code=200, payload={"data": {"data": "ignored"}})}
    )

    with pytest.raises(KeyError):
        await backend.fetch(_BLOCKED_ID)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "identifier", [f"../password/{_HIDDEN_ID}", f"%2E%2E/item/{_HIDDEN_ID}", _HIDDEN_ID.upper(), "not-an-id"]
)
@pytest.mark.parametrize("operation", ["fetch", "fetch_json", "write", "fetch_metadata", "fetch_entry"])
async def test_bitwarden_refuses_anything_but_an_item_id_before_asking_bw_serve(
    identifier: str, operation: str
) -> None:
    """Another spelling of a hidden id would get past `hide`, which compares the identifier as given."""
    backend = BitwardenBackend(
        name="bw", base_url="http://bitwarden.local", cfg=BitwardenCredentialBackendConfig(hide=[_HIDDEN_ID])
    )
    fake_client = FakeBitwardenClient({})
    backend._client = fake_client  # type: ignore[assignment]
    operations = {
        "fetch": lambda: backend.fetch(identifier),
        "fetch_json": lambda: backend.fetch(identifier, "json"),
        "write": lambda: backend.write(identifier, "value"),
        "fetch_metadata": lambda: backend.fetch_metadata(identifier),
        "fetch_entry": lambda: backend.fetch_entry(identifier),
    }

    with pytest.raises(KeyError):
        await operations[operation]()
    assert fake_client.calls == []


@pytest.mark.asyncio
async def test_bitwarden_fetch_connection_error_has_clear_message() -> None:
    request = httpx.Request("GET", f"http://bitwarden.local/object/password/{_ID_1}")
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=BitwardenCredentialBackendConfig())
    backend._client = _FailingBitwardenClient(httpx.ConnectError("All connection attempts failed", request=request))  # type: ignore[assignment]

    with pytest.raises(CredentialBackendError) as exc_info:
        await backend.fetch(_ID_1)

    message = str(exc_info.value)
    assert "Bitwarden credential backend 'bw' is unreachable" in message
    assert "Check that the `bw serve` sidecar or proxy is running" in message
    assert "All connection attempts failed" not in message


@pytest.mark.asyncio
async def test_bitwarden_fetch_metadata_success() -> None:
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=BitwardenCredentialBackendConfig())
    backend._client = FakeBitwardenClient(  # type: ignore[assignment]
        {f"/object/item/{_ID_2}": FakeResponse(status_code=200, payload={"data": {"name": "GitHub Token"}})}
    )

    meta = await backend.fetch_metadata(_ID_2)
    assert meta.vault_path == f"bw/{_ID_2}"
    assert meta.name == "GitHub Token"


@pytest.mark.asyncio
async def test_bitwarden_list_filters_hidden_and_passes_query() -> None:
    cfg = BitwardenCredentialBackendConfig(hide=[_HIDDEN_ID])
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=cfg)
    fake_client = FakeBitwardenClient(
        {
            "/list/object/items?search=git": FakeResponse(
                status_code=200,
                payload={
                    "data": {
                        "data": [
                            {"id": _VISIBLE_ID, "name": "GitHub"},
                            {"id": _HIDDEN_ID, "name": "Hidden"},
                        ]
                    }
                },
            )
        }
    )
    backend._client = fake_client  # type: ignore[assignment]

    items = await backend.search("git")
    assert [item.vault_path for item in items] == [f"bw/{_VISIBLE_ID}"]
    assert fake_client.calls == [("/list/object/items", {"search": "git"})]


@pytest.mark.asyncio
async def test_build_registry_bitwarden_backend(tmp_path: Path) -> None:
    config = CredentialsConfig(
        backends={"bw": BitwardenCredentialBackendConfig(type="bitwarden", url="http://bitwarden.local")}
    )
    reg = await build_credential_registry(config, tmp_path)
    assert "bw" in reg.backend_names


# ---------------------------------------------------------------------------
# Entries for the browser's credential picker
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_file_entries_carry_only_name_path_and_backend(file_backend: FileVaultBackend) -> None:
    assert await file_backend.search_entries("GIT") == [
        CredentialEntry(vault_path="dev/github-token", name="github-token", backend="dev")
    ]
    entry = await file_backend.fetch_entry("gmail")
    assert (entry.type, entry.username, entry.host, entry.folder) == (None, None, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cfg",
    [FileCredentialBackendConfig(hide=["gmail"]), FileCredentialBackendConfig(expose=["github-token"])],
)
async def test_file_entries_honour_the_exposure_rules(tmp_path: Path, cfg: FileCredentialBackendConfig) -> None:
    backend = FileVaultBackend(name="dev", path=_write_env(tmp_path, "gmail=a\ngithub-token=b\n"), cfg=cfg)

    assert [entry.vault_path for entry in await backend.search_entries("g")] == ["dev/github-token"]
    with pytest.raises(KeyError):
        await backend.fetch_entry("gmail")


_FOLDERS = FakeResponse(
    status_code=200,
    payload={"data": {"data": [{"id": None, "name": "No Folder"}, {"id": "f-1", "name": "Work"}]}},
)
_GOOGLE_LOGIN = {
    "id": _LOGIN_ID,
    "name": "Google",
    "type": 1,
    "folderId": "f-1",
    "login": {
        "username": "alice@example.com",
        "uris": [{"uri": "accounts.google.com/signin"}, {"uri": "other.example"}],
    },
}
_GOOGLE_NOTE = {"id": _NOTE_ID, "name": "Google OAuth", "type": 2, "folderId": None, "login": None}


@pytest.mark.asyncio
async def test_bitwarden_entries_show_username_host_folder_and_type() -> None:
    cfg = BitwardenCredentialBackendConfig(hide=[_HIDDEN_ID])
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=cfg)
    hidden = {"id": _HIDDEN_ID, "name": "Google Hidden", "type": 1, "folderId": "f-1"}
    backend._client = FakeBitwardenClient(  # type: ignore[assignment]
        {
            "/list/object/items?search=google": FakeResponse(
                status_code=200, payload={"data": {"data": [_GOOGLE_LOGIN, hidden, _GOOGLE_NOTE]}}
            ),
            "/list/object/folders": _FOLDERS,
        }
    )

    assert await backend.search_entries("google") == [
        CredentialEntry(
            vault_path=f"bw/{_LOGIN_ID}",
            name="Google",
            backend="bw",
            type="login",
            username="alice@example.com",
            host="accounts.google.com",
            folder="Work",
        ),
        CredentialEntry(vault_path=f"bw/{_NOTE_ID}", name="Google OAuth", backend="bw", type="secure_note"),
    ]


@pytest.mark.asyncio
async def test_bitwarden_entries_without_folders_skip_the_folder_list() -> None:
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=BitwardenCredentialBackendConfig())
    fake_client = FakeBitwardenClient(
        {"/list/object/items?search=google": FakeResponse(status_code=200, payload={"data": {"data": [_GOOGLE_NOTE]}})}
    )
    backend._client = fake_client  # type: ignore[assignment]

    await backend.search_entries("google")

    assert fake_client.calls == [("/list/object/items", {"search": "google"})]


@pytest.mark.asyncio
async def test_bitwarden_entry_lookup_resolves_its_folder() -> None:
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=BitwardenCredentialBackendConfig())
    backend._client = FakeBitwardenClient(  # type: ignore[assignment]
        {
            f"/object/item/{_LOGIN_ID}": FakeResponse(status_code=200, payload={"data": _GOOGLE_LOGIN}),
            "/list/object/folders": _FOLDERS,
        }
    )

    entry = await backend.fetch_entry(_LOGIN_ID)

    assert (entry.name, entry.username, entry.folder) == ("Google", "alice@example.com", "Work")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cfg",
    [BitwardenCredentialBackendConfig(hide=[_LOGIN_ID]), BitwardenCredentialBackendConfig(expose=[_NOTE_ID])],
)
async def test_bitwarden_entries_honour_the_exposure_rules(cfg: BitwardenCredentialBackendConfig) -> None:
    backend = BitwardenBackend(name="bw", base_url="http://bitwarden.local", cfg=cfg)
    fake_client = FakeBitwardenClient(
        {
            "/list/object/items?search=google": FakeResponse(
                status_code=200, payload={"data": {"data": [_GOOGLE_LOGIN, _GOOGLE_NOTE]}}
            ),
            f"/object/item/{_LOGIN_ID}": FakeResponse(status_code=200, payload={"data": _GOOGLE_LOGIN}),
        }
    )
    backend._client = fake_client  # type: ignore[assignment]

    assert [entry.vault_path for entry in await backend.search_entries("google")] == [f"bw/{_NOTE_ID}"]
    with pytest.raises(KeyError):
        await backend.fetch_entry(_LOGIN_ID)
    assert (f"/object/item/{_LOGIN_ID}", None) not in fake_client.calls


@pytest.mark.asyncio
async def test_registry_resolves_an_entry_by_vault_path(file_backend: FileVaultBackend) -> None:
    reg = CredentialRegistry()
    reg.register("dev", file_backend)

    assert (await reg.fetch_entry("dev/gmail")).name == "gmail"
    assert [entry.vault_path for entry in await reg.search_entries("ssh")] == ["dev/ssh-key"]
    with pytest.raises(KeyError):
        await reg.fetch_entry("other/gmail")

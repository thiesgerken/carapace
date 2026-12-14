from __future__ import annotations

import argparse
import io
import runpy
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest


@pytest.mark.parametrize(
    ("code", "reason", "body", "expected"),
    [
        (400, "Bad Request", b"login retrieval is unsupported", "login retrieval is unsupported"),
        (
            403,
            "Forbidden",
            b"Sentinel denied this operation. Not needed for the task.",
            "Sentinel denied this operation. Not needed for the task.",
        ),
        (404, "Not Found", b"", "credential not found: files/key"),
        (500, "Internal Server Error", b"", "500 Internal Server Error"),
        (503, "Service Unavailable", b"internal detail", "503 Service Unavailable"),
    ],
)
def test_get_prints_http_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    code: int,
    reason: str,
    body: bytes,
    expected: str,
) -> None:
    namespace = runpy.run_path(str(Path(__file__).parents[1] / "sandbox" / "ccred"))
    error = urllib.error.HTTPError(
        "http://carapace/credentials/files/key?kind=login",
        code,
        reason,
        {},
        io.BytesIO(body),
    )

    def fail(_request: urllib.request.Request) -> Any:
        raise error

    monkeypatch.setenv("CARAPACE_API_URL", "http://carapace")
    monkeypatch.setattr(urllib.request, "urlopen", fail)

    with pytest.raises(SystemExit) as exc_info:
        namespace["cmd_get"](argparse.Namespace(vault_path="files/key", kind="login", refresh=False, output=None))

    assert exc_info.value.code == 1
    assert capsys.readouterr().err == f"error: {expected}\n"


@pytest.mark.parametrize("command", ["cmd_get", "cmd_list", "cmd_search"])
def test_disabled_file_backend_explains_how_to_reenable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    namespace = runpy.run_path(str(Path(__file__).parents[1] / "sandbox" / "ccred"))
    message = "File backend disabled. Set CARAPACE_ALLOW_FILE_CREDENTIAL_BACKEND=true."

    def fail(request: urllib.request.Request) -> Any:
        raise urllib.error.HTTPError(
            request.full_url,
            503,
            "Service Unavailable",
            {"X-Carapace-Error": "file-backend-disabled"},
            io.BytesIO(message.encode()),
        )

    monkeypatch.setenv("CARAPACE_API_URL", "http://carapace")
    monkeypatch.setattr(urllib.request, "urlopen", fail)
    with pytest.raises(SystemExit) as exc_info:
        namespace[command](argparse.Namespace(vault_path="dev/key", kind="password", refresh=False, query="key"))

    assert exc_info.value.code == 1
    assert capsys.readouterr() == ("", f"error: {message}\n")


def test_list_prints_the_denial(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    namespace = runpy.run_path(str(Path(__file__).parents[1] / "sandbox" / "ccred"))

    def fail(_request: urllib.request.Request) -> Any:
        raise urllib.error.HTTPError(
            "http://carapace/credentials", 403, "Forbidden", {}, io.BytesIO(b"User denied this operation.")
        )

    monkeypatch.setenv("CARAPACE_API_URL", "http://carapace")
    monkeypatch.setattr(urllib.request, "urlopen", fail)

    with pytest.raises(SystemExit) as exc_info:
        namespace["cmd_list"](argparse.Namespace())

    assert exc_info.value.code == 1
    assert capsys.readouterr().err == "error: User denied this operation.\n"


@pytest.mark.parametrize(
    ("refresh", "url"),
    [(False, "http://carapace/oauth-token/demo/oauth"), (True, "http://carapace/oauth-token/demo/oauth?refresh=true")],
)
def test_an_access_token_comes_from_its_own_endpoint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], refresh: bool, url: str
) -> None:
    namespace = runpy.run_path(str(Path(__file__).parents[1] / "sandbox" / "ccred"))
    requested: list[str] = []

    def answer(request: urllib.request.Request) -> Any:
        requested.append(request.full_url)
        return io.BytesIO(b"access-token")

    monkeypatch.setenv("CARAPACE_API_URL", "http://carapace")
    monkeypatch.setattr(urllib.request, "urlopen", answer)

    namespace["cmd_get"](
        argparse.Namespace(vault_path="demo/oauth", kind="oauth_access_token", refresh=refresh, output=None)
    )

    assert (requested, capsys.readouterr().out) == ([url], "access-token")

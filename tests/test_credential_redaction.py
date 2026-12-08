"""A credential value the sandbox received never reaches the model, the stored events or the clients as itself."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib.parse import quote

import pytest

from carapace.credentials.redaction import VendedCredentials
from carapace.models.tooling import ToolResult
from carapace.sandbox.runtime import ExecResult
from tests.test_exec_streams import _deps, _run_exec

SECRET = "hunter2-Xq9!zv"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


@pytest.mark.asyncio
async def test_a_value_printed_by_exec_is_redacted_for_the_model_the_stored_event_and_the_streams(
    tmp_path: Path,
) -> None:
    results: list[ToolResult] = []
    deps = _deps(tmp_path, ExecResult.from_streams(1, f"token={SECRET}\n", f"auth failed for {SECRET}\n"), results)
    deps.vended_credentials.record("bw/shop", "password", SECRET)

    text = await _run_exec(deps)

    [result] = results
    assert result.streams is not None
    for seen in (text, result.output, result.streams.stdout.text, result.streams.stderr.text):
        assert SECRET not in seen
        assert "[REDACTED:bw/shop]" in seen
    assert text == "token=[REDACTED:bw/shop]\n\n[stderr] auth failed for [REDACTED:bw/shop]\n\n[exit code: 1]"


@pytest.mark.parametrize(
    "printed",
    [quote(SECRET, safe=""), _b64(SECRET), _b64(f"alice:{SECRET}")],
    ids=["url-encoded", "base64", "basic-auth"],
)
@pytest.mark.asyncio
async def test_each_encoding_of_a_value_is_redacted(tmp_path: Path, printed: str) -> None:
    results: list[ToolResult] = []
    deps = _deps(tmp_path, ExecResult.from_streams(0, f"Authorization: Basic {printed}\n", ""), results)
    deps.vended_credentials.record("bw/shop", "login", "alice")
    deps.vended_credentials.record("bw/shop", "password", SECRET)

    text = await _run_exec(deps)

    assert text == "Authorization: Basic [REDACTED:bw/shop]\n"


@pytest.mark.asyncio
async def test_a_value_on_the_truncation_boundary_survives_in_neither_the_preview_nor_the_spill(tmp_path: Path) -> None:
    results: list[ToolResult] = []
    # The preview keeps half the limit: 20 characters, which end in the middle of the value.
    output = "x" * 14 + SECRET + "y" * 30
    deps = _deps(tmp_path, ExecResult.from_streams(0, output, ""), results, max_chars=40)
    deps.vended_credentials.record("bw/shop", "password", SECRET)

    text = await _run_exec(deps)

    assert SECRET[:6] not in text
    [result] = results
    assert result.streams is not None and SECRET[:6] not in result.streams.stdout.text
    spilled = deps.sandbox.file_write.await_args.args[2]
    assert spilled == "x" * 14 + "[REDACTED:bw/shop]" + "y" * 30


def test_a_json_item_redacts_its_long_leaves_but_keeps_the_username_the_uris_and_short_leaves() -> None:
    item = {
        "login": {"username": "alice@example.com", "password": SECRET, "uris": [{"uri": "https://shop.example.com"}]},
        "fields": [{"name": "pin", "value": "1234"}, {"name": "api key", "value": "sk-live-abcdef123"}],
    }
    vended = VendedCredentials()
    vended.record("bw/shop", "json", json.dumps(item))

    text = vended.redact("alice@example.com https://shop.example.com pin 1234 key sk-live-abcdef123 pw " + SECRET)

    assert text == "alice@example.com https://shop.example.com pin 1234 key [REDACTED:bw/shop] pw [REDACTED:bw/shop]"
    # The item's login name pairs with its password for HTTP Basic.
    assert vended.redact(_b64(f"alice@example.com:{SECRET}")) == "[REDACTED:bw/shop]"


def test_two_credentials_in_one_output_each_name_their_own_path() -> None:
    vended = VendedCredentials()
    vended.record("bw/shop", "password", SECRET)
    vended.record("demo/oauth", "password", "ya29.access-token-value")

    text = vended.redact(f"a={SECRET} b=ya29.access-token-value")

    assert text == "a=[REDACTED:bw/shop] b=[REDACTED:demo/oauth]"


@pytest.mark.asyncio
async def test_a_session_that_never_fetched_the_value_leaves_the_text_alone(tmp_path: Path) -> None:
    results: list[ToolResult] = []
    deps = _deps(tmp_path, ExecResult.from_streams(0, f"token={SECRET}\n", ""), results)

    text = await _run_exec(deps)

    assert text == f"token={SECRET}\n"


def test_a_bitwarden_item_keeps_its_id_name_and_dates_so_vault_paths_and_names_stay_readable() -> None:
    item_id = "2f0a7c3e-9b1d-4e5a-8c6f-1a2b3c4d5e6f"
    item = {
        "object": "item",
        "id": item_id,
        "organizationId": "7d9e1f2a-3b4c-4d5e-8f60-718293a4b5c6",
        "folderId": "0e1d2c3b-4a59-4687-9a8b-7c6d5e4f3a2b",
        "collectionIds": ["5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"],
        "type": 1,
        "name": "Shop account",
        "notes": "recovery code 4417-2290-8831",
        "login": {
            "username": "alice",
            "password": SECRET,
            "uris": [{"match": None, "uri": "https://shop.example.com"}],
        },
        "creationDate": "2026-11-01T08:00:00.000Z",
        "revisionDate": "2026-12-01T08:00:00.000Z",
    }
    vended = VendedCredentials()
    vended.record(f"bw/{item_id}", "json", json.dumps(item))

    text = vended.redact(f"bw/{item_id} Shop account 2026-12-01T08:00:00.000Z {SECRET} recovery code 4417-2290-8831")

    marker = f"[REDACTED:bw/{item_id}]"
    assert text == f"bw/{item_id} Shop account 2026-12-01T08:00:00.000Z {marker} {marker}"


def test_a_marker_is_never_searched_again() -> None:
    # A value that also occurs in a vault path must not rewrite the marker that names it.
    vended = VendedCredentials()
    vended.record(
        "vault/very-long-shared-secret-value-0123456789", "password", "very-long-shared-secret-value-0123456789"
    )

    assert vended.redact("x very-long-shared-secret-value-0123456789") == (
        "x [REDACTED:vault/very-long-shared-secret-value-0123456789]"
    )


def test_overlapping_values_are_each_replaced_whole() -> None:
    vended = VendedCredentials()
    vended.record("bw/short", "password", "abcdefgh12")
    vended.record("bw/long", "password", "abcdefgh1234")

    assert vended.redact("abcdefgh1234 abcdefgh12") == "[REDACTED:bw/long] [REDACTED:bw/short]"


def test_a_value_shorter_than_the_floor_is_left_alone() -> None:
    vended = VendedCredentials()
    vended.record("bw/pin", "password", "4417")

    assert vended.redact("pin 4417") == "pin 4417"

"""The `mcp` bridge in the sandbox: an MCP server's tools as a command line, against a real stdio server."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import textwrap
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

MCP = Path(__file__).resolve().parents[1] / "sandbox" / "mcp"

_SERVER = textwrap.dedent(
    """
    import json
    from enum import Enum
    from mcp.server.mcpserver import MCPServer

    mcp = MCPServer("demo")

    @mcp.tool()
    def echo(text: str, times: int = 1, shout: bool = False) -> str:
        "Echo text a number of times.\\n\\nMore detail."
        out = " ".join([text] * times)
        return out.upper() if shout else out

    @mcp.tool()
    def tag(names: list[str], filter: dict | None = None) -> str:
        "Show what arrived."
        return json.dumps({"names": names, "filter": filter}, sort_keys=True)

    @mcp.tool()
    def describe(schema: str, help: str = "") -> str:
        "Properties named like the bridge's own flags."
        return f"{schema}|{help}"

    class Mode(str, Enum):
        hybrid = "hybrid"
        keyword = "keyword"

    @mcp.tool()
    def search(query: str, mode: Mode | None = None, limit: int | None = None) -> str:
        "Optional arguments, one of them a named enum."
        return json.dumps({"query": query, "mode": mode, "limit": limit})

    @mcp.tool()
    def fail() -> str:
        "Always fails."
        raise ValueError("broken on purpose")

    if __name__ == "__main__":
        mcp.run()
    """
)


@pytest.fixture
def server(tmp_path: Path) -> str:
    path = tmp_path / "server.py"
    path.write_text(_SERVER)
    return f"{sys.executable} {path}"


def _mcp(server: str, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(MCP), "--name", "demo", "--stdio", server, *args],
        capture_output=True,
        text=True,
        input=stdin,
        check=False,
    )


def test_list_tools_shows_names_and_first_description_lines(server: str) -> None:
    done = _mcp(server, "--list-tools")

    assert done.stdout.splitlines() == [
        "echo\tEcho text a number of times.",
        "tag\tShow what arrived.",
        "describe\tProperties named like the bridge's own flags.",
        "search\tOptional arguments, one of them a named enum.",
        "fail\tAlways fails.",
    ]


def test_list_tools_as_json_carries_the_schemas(server: str) -> None:
    tools = json.loads(_mcp(server, "--list-tools", "--json").stdout)

    assert tools[0]["input_schema"]["required"] == ["text"]


def test_typed_flags_call_the_tool(server: str) -> None:
    done = _mcp(server, "echo", "--text", "hi", "--times", "2", "--shout")

    assert (done.returncode, done.stdout) == (0, "HI HI\n")


def test_arrays_of_scalars_repeat_and_nested_values_take_json(server: str, tmp_path: Path) -> None:
    (tmp_path / "filter.json").write_text('{"state": "open"}')

    done = _mcp(server, "tag", "--names", "a", "--names", "b", "--filter", f"@{tmp_path / 'filter.json'}")

    assert json.loads(done.stdout) == {"names": ["a", "b"], "filter": {"state": "open"}}


def test_the_whole_body_can_come_from_stdin(server: str) -> None:
    done = _mcp(server, "tag", "--json", "-", stdin='{"names": ["x"]}')

    assert json.loads(done.stdout) == {"names": ["x"], "filter": None}


def test_json_body_and_flags_conflict(server: str) -> None:
    done = _mcp(server, "echo", "--json", '{"text": "a"}', "--times", "2")

    assert done.returncode == 2
    assert "--json conflicts with --times" in done.stderr


def test_a_missing_required_argument_is_a_usage_error(server: str) -> None:
    done = _mcp(server, "echo", "--times", "2")

    assert done.returncode == 2
    assert "missing required argument: --text" in done.stderr


def test_help_and_schema_describe_one_tool(server: str) -> None:
    help_text = _mcp(server, "echo", "--help").stdout
    schema = json.loads(_mcp(server, "echo", "--schema").stdout)

    assert "usage: demo echo" in help_text
    assert "--shout, --no-shout" in help_text
    assert schema["properties"]["times"]["type"] == "integer"


def test_a_tool_error_fails_with_its_message(server: str) -> None:
    done = _mcp(server, "fail")

    assert done.returncode == 1
    assert "broken on purpose" in done.stderr


def test_an_unknown_tool_points_to_the_list(server: str) -> None:
    done = _mcp(server, "nope")

    assert done.returncode == 2
    assert "unknown tool 'nope'" in done.stderr


def test_credentials_apply_to_http_servers_only(server: str) -> None:
    done = _mcp(server, "--oauth", "personal/example", "--list-tools")

    assert done.returncode == 2
    assert "apply to --url" in done.stderr


_HTTP_SERVER = textwrap.dedent(
    """
    import sys

    import uvicorn
    from mcp.server.mcpserver import MCPServer

    mcp = MCPServer("demo")

    @mcp.tool()
    def whoami() -> str:
        "Answer when authorized."
        return "authorized"

    app = mcp.streamable_http_app(stateless_http=True, json_response=True)

    async def require_token(scope, receive, send):
        headers = dict(scope.get("headers", []))
        if scope["type"] == "http" and headers.get(b"authorization") != b"Bearer good":
            await send({"type": "http.response.start", "status": 401, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        await app(scope, receive, send)

    uvicorn.run(require_token, host="127.0.0.1", port=int(sys.argv[1]), log_level="error")
    """
)


@pytest.fixture
def http_url(tmp_path: Path) -> Iterator[str]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    script = tmp_path / "http_server.py"
    script.write_text(_HTTP_SERVER)
    server = subprocess.Popen([sys.executable, str(script), str(port)])
    try:
        for _ in range(100):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.terminate()
        server.wait()


def _mcp_http(tmp_path: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the bridge without proxy settings, and with a `ccred` stand-in that logs its calls."""
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    ccred = stubs / "ccred"
    ccred.write_text('#!/bin/sh\necho "$*" >> "$CALLS"\ncase "$*" in *--refresh*) echo good;; *) echo stale;; esac\n')
    ccred.chmod(0o755)
    base = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    return subprocess.run(
        [sys.executable, str(MCP), *args],
        capture_output=True,
        text=True,
        env=base | {"PATH": f"{stubs}:{base['PATH']}", "CALLS": str(tmp_path / "calls")} | env,
        check=False,
    )


def test_an_http_server_gets_the_bearer_token(tmp_path: Path, http_url: str) -> None:
    done = _mcp_http(tmp_path, "--url", http_url, "--bearer-env", "TOKEN", "whoami", env={"TOKEN": "good"})

    assert (done.returncode, done.stdout) == (0, "authorized\n")


def test_a_rejected_oauth_token_is_refreshed_once_for_the_whole_call(tmp_path: Path, http_url: str) -> None:
    done = _mcp_http(tmp_path, "--url", http_url, "--oauth", "demo/oauth", "whoami", env={})

    assert (done.returncode, done.stdout) == (0, "authorized\n")
    assert (tmp_path / "calls").read_text().splitlines() == [
        "get demo/oauth --access-token",
        "get demo/oauth --access-token --refresh",
    ]


def test_a_property_named_like_a_bridge_flag_is_passed_with_json(server: str) -> None:
    help_text = _mcp(server, "describe", "--help").stdout
    done = _mcp(server, "describe", "--json", '{"schema": "s", "help": "h"}')

    assert "Without a flag, because the name is taken: schema, help" in " ".join(help_text.split())
    assert (done.returncode, done.stdout) == (0, "s|h\n")


# Python versions differ in whether they quote the choices.
_NAMES_THE_CHOICES = re.compile(r"argument --mode: invalid choice: 'fuzzy' \(choose from '?hybrid'?, '?keyword'?\)")


def test_an_optional_enum_and_an_optional_scalar_are_plain_flags(server: str) -> None:
    done = _mcp(server, "search", "--query", "tax", "--mode", "keyword", "--limit", "3")

    # The server gets a string and a number, as it would from a JSON flag.
    assert json.loads(done.stdout) == {"query": "tax", "mode": "keyword", "limit": 3}

    refused = _mcp(server, "search", "--query", "tax", "--mode", "fuzzy")

    assert refused.returncode == 2
    assert _NAMES_THE_CHOICES.search(refused.stderr)
    assert "--mode {hybrid,keyword}" in _mcp(server, "search", "--help").stdout


def _bridge() -> Any:
    """The bridge as a module: it has no `.py` suffix, so it cannot be imported by name."""
    loader = importlib.machinery.SourceFileLoader("mcp_bridge", str(MCP))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    # Dataclasses look their module up while they are defined.
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def _parse(properties: dict[str, Any], *argv: str, **root: Any) -> dict[str, Any]:
    tool = {"name": "search", "description": "", "input_schema": {"type": "object", "properties": properties, **root}}
    parsed = _bridge()._tool_parser("ferret", tool).parse_args(list(argv))
    return {key.removeprefix("arg:"): value for key, value in vars(parsed).items() if key.startswith("arg:")}


_NULL = {"type": "null"}
# What schemars publishes for `mode: Option<SearchMode>`, by version and by whether the variants have doc comments.
_OPTIONAL_ENUMS: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "schemars 1, documented variants": (
        {"description": "Which halves run.", "anyOf": [{"$ref": "#/$defs/SearchMode"}, _NULL]},
        {
            "$defs": {
                "SearchMode": {
                    "description": "Which halves of a search run.",
                    "oneOf": [
                        {"description": "Both.", "type": "string", "const": "hybrid"},
                        {"description": "BM25 alone.", "type": "string", "const": "keyword"},
                    ],
                }
            }
        },
    ),
    "schemars 1, plain variants": (
        {"anyOf": [{"$ref": "#/$defs/SearchMode"}, _NULL]},
        {"$defs": {"SearchMode": {"type": "string", "enum": ["hybrid", "keyword"]}}},
    ),
    "schemars 0.8, documented variants": (
        {"anyOf": [{"$ref": "#/definitions/SearchMode"}, _NULL]},
        {
            "definitions": {
                "SearchMode": {
                    "oneOf": [
                        {"description": "Both.", "type": "string", "enum": ["hybrid"]},
                        {"description": "BM25 alone.", "type": "string", "enum": ["keyword"]},
                    ]
                }
            }
        },
    ),
    "schemars 0.8, required with a description": (
        {"description": "Which halves run.", "allOf": [{"$ref": "#/definitions/SearchMode"}]},
        {"definitions": {"SearchMode": {"type": "string", "enum": ["hybrid", "keyword"]}}},
    ),
    "inlined": ({"type": ["string", "null"], "enum": ["hybrid", "keyword", None]}, {}),
    "inlined, one const per variant": ({"oneOf": [{"const": "hybrid"}, {"const": "keyword"}, {"const": None}]}, {}),
}


@pytest.mark.parametrize("shape", _OPTIONAL_ENUMS)
def test_an_enum_is_a_plain_flag_however_its_schema_spells_it(shape: str, capsys: pytest.CaptureFixture[str]) -> None:
    prop, root = _OPTIONAL_ENUMS[shape]

    assert _parse({"mode": prop}, "--mode", "keyword", **root) == {"mode": "keyword"}
    with pytest.raises(SystemExit):
        _parse({"mode": prop}, "--mode", "fuzzy", **root)
    assert _NAMES_THE_CHOICES.search(capsys.readouterr().err)


def test_a_schema_that_names_its_type_is_decided_by_it_whatever_narrows_it() -> None:
    day = {"type": "string", "anyOf": [{"format": "date"}, {"format": "date-time"}]}
    mode = {"type": "string", "enum": ["hybrid", "keyword"], "oneOf": [{"const": "hybrid"}, {"const": "keyword"}]}

    assert _parse({"day": day, "mode": mode}, "--day", "2026-01-01", "--mode", "keyword") == {
        "day": "2026-01-01",
        "mode": "keyword",
    }


def test_an_array_of_a_named_enum_repeats_its_flag() -> None:
    kinds = {"type": "array", "items": {"$ref": "#/$defs/Kind"}}
    root = {"$defs": {"Kind": {"type": "string", "enum": ["mail", "note"]}}}

    assert _parse({"kinds": kinds}, "--kinds", "mail", "--kinds", "note", **root) == {"kinds": ["mail", "note"]}


@pytest.mark.parametrize(
    "prop",
    [
        {"anyOf": [{"type": "string"}, {"type": "integer"}]},
        {"anyOf": [{"$ref": "#/$defs/Filter"}, _NULL]},
        {"allOf": [{"enum": ["a", "b"]}, {"enum": ["b", "c"]}]},
        {"$ref": "#/$defs/Loop"},
        {"$ref": "#/$defs/Missing"},
        {"$ref": "https://example.com/schema.json#/$defs/SearchMode"},
        {},
    ],
    ids=[
        "two scalar types",
        "an object",
        "several schemas that must all hold",
        "a ref to itself",
        "a ref to nothing",
        "a remote ref",
        "anything",
    ],
)
def test_what_does_not_come_to_one_scalar_still_takes_json(prop: dict[str, Any]) -> None:
    root = {"$defs": {"Filter": {"type": "object"}, "Loop": {"$ref": "#/$defs/Loop"}}}

    assert _parse({"value": prop}, "--value", '{"state": "open"}', **root) == {"value": {"state": "open"}}

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai import RunContext
from pydantic_ai.messages import BinaryContent, ToolReturn
from pydantic_ai.models import Model
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import RunUsage

from carapace.agent.autonomy import AutonomyStreak
from carapace.agent.deps import Deps
from carapace.agent.tools import (
    _image_media_type,
    build_system_prompt,
    create_agent,
)
from carapace.builder.skill_builds import SkillBuilds
from carapace.builder.skill_updates import no_fetch_credentials
from carapace.credentials import CredentialRegistry
from carapace.credentials.redaction import VendedCredentials
from carapace.git.store import GitStore
from carapace.llm import model_supports_vision
from carapace.model_catalog import CatalogModel
from carapace.models.config import Config
from carapace.models.session import SessionState
from carapace.models.tooling import ToolResult
from carapace.sandbox.manager import SandboxManager
from carapace.security.context import SessionSecurity
from carapace.server.model_catalogs import Listing, with_catalog
from carapace.usage import UsageTracker
from tests.model_entries import agent_config, model_entry

VISION_MODEL = "anthropic:claude-sonnet-4-6"
TEXT_MODEL = "anthropic:claude-haiku-5-5"


def _config(*, vision_default: bool) -> Config:
    return Config(
        agent=agent_config(
            model_entry("anthropic:claude-sonnet-4-6", vision=vision_default),
            model_entry("anthropic:claude-haiku-5-5"),
            model=VISION_MODEL,
        )
    )


def _deps(tmp_path: Path, *, model_id: str, vision: bool, results: list[ToolResult]) -> Deps:
    sandbox = MagicMock(spec=SandboxManager)
    sandbox.file_read = AsyncMock(return_value="TEXT-STUB")
    sandbox.file_read_bytes = AsyncMock(return_value=b"\x89PNG-bytes")
    return Deps(
        skill_builds=SkillBuilds(None, no_fetch_credentials),
        config=_config(vision_default=vision),
        data_dir=tmp_path,
        knowledge_dir=tmp_path,
        session_state=SessionState.now(origin="user", session_id="s1", unattended=False),
        sandbox=sandbox,
        security=SessionSecurity("s1", unattended=False),
        git_store=MagicMock(spec=GitStore),
        agent_model=MagicMock(spec=Model),
        agent_model_id=model_id,
        usage_tracker=UsageTracker(),
        autonomy=AutonomyStreak(),
        credential_registry=CredentialRegistry(),
        vended_credentials=VendedCredentials(),
        load_session_events=list,
        save_session_state=lambda: None,
        record_skill_use=lambda _skill: None,
        move_session=AsyncMock(),
        tool_result_callback=results.append,
    )


def _read_tool(deps: Deps):
    agent = create_agent(deps)
    return agent._function_toolset.tools["read"]


def _ctx(deps: Deps) -> RunContext[Deps]:
    return RunContext(deps=deps, model=MagicMock(spec=Model), usage=RunUsage(), tool_call_approved=True)


# --- pure helpers ---


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a.png", "image/png"),
        ("a.PNG", "image/png"),
        ("a.jpg", "image/jpeg"),
        ("a.jpeg", "image/jpeg"),
        ("a.gif", "image/gif"),
        ("a.webp", "image/webp"),
        ("a.svg", None),
        ("a.txt", None),
        ("noext", None),
    ],
)
def test_image_media_type(name: str, expected: str | None) -> None:
    assert _image_media_type(name) == expected


def test_model_supports_vision() -> None:
    cfg = _config(vision_default=True)
    assert model_supports_vision(cfg, VISION_MODEL) is True
    assert model_supports_vision(cfg, TEXT_MODEL) is False
    assert model_supports_vision(cfg, "anthropic:unknown") is False


def test_vision_does_not_change_the_tool_definition(tmp_path: Path) -> None:
    """It is part of the cached prompt prefix, and vision can change while a session runs."""
    with_vision, without = (
        _read_tool(_deps(tmp_path, model_id=VISION_MODEL, vision=vision, results=[])) for vision in (True, False)
    )
    assert with_vision.tool_def == without.tool_def


def test_a_catalog_sync_changes_nothing_that_the_provider_caches(tmp_path: Path) -> None:
    """The system prompt and all tools, not just the one for images."""
    before = _deps(tmp_path, model_id="anthropic:claude-haiku-5-5", vision=False, results=[])
    listed = CatalogModel(
        name="claude-haiku-5-5",
        context_window=1_000_000,
        vision=True,
        tools=True,
        thinking=True,
        thinking_efforts=("low",),
    )
    entries = with_catalog(before.config.agent.available_models, "anthropic", Listing([listed]), listed_before=())
    agent = before.config.agent.model_copy(update={"available_models": entries})
    after = before.model_copy(update={"config": before.config.model_copy(update={"agent": agent})})
    assert model_supports_vision(after.config, after.agent_model_id)

    def cached(deps: Deps) -> tuple[str, dict[str, ToolDefinition]]:
        tools = create_agent(deps)._function_toolset.tools
        return build_system_prompt(deps), {name: tool.tool_def for name, tool in tools.items()}

    assert cached(after) == cached(before)


# --- branch behavior ---


@pytest.mark.anyio
async def test_image_injected_when_vision_and_default_call(tmp_path: Path) -> None:
    results: list[ToolResult] = []
    deps = _deps(tmp_path, model_id=VISION_MODEL, vision=True, results=results)
    out = await _read_tool(deps).function(_ctx(deps), "logo.png")
    assert isinstance(out, ToolReturn)
    blocks = [c for c in out.content if isinstance(c, BinaryContent)]
    assert len(blocks) == 1
    assert blocks[0].media_type == "image/png"
    assert blocks[0].data == b"\x89PNG-bytes"
    deps.sandbox.file_read.assert_not_awaited()
    # callback still records a text summary
    assert results and isinstance(results[-1].output, str)


@pytest.mark.anyio
async def test_line_numbers_force_text_read(tmp_path: Path) -> None:
    deps = _deps(tmp_path, model_id=VISION_MODEL, vision=True, results=[])
    out = await _read_tool(deps).function(_ctx(deps), "logo.png", offset=0)
    assert out == "TEXT-STUB"
    deps.sandbox.file_read_bytes.assert_not_awaited()


@pytest.mark.anyio
async def test_svg_always_text(tmp_path: Path) -> None:
    deps = _deps(tmp_path, model_id=VISION_MODEL, vision=True, results=[])
    out = await _read_tool(deps).function(_ctx(deps), "icon.svg")
    assert out == "TEXT-STUB"
    deps.sandbox.file_read_bytes.assert_not_awaited()


@pytest.mark.anyio
async def test_no_vision_reads_text(tmp_path: Path) -> None:
    deps = _deps(tmp_path, model_id=VISION_MODEL, vision=False, results=[])
    out = await _read_tool(deps).function(_ctx(deps), "logo.png")
    assert out == "TEXT-STUB\n\nNote: your model takes no image input, so you can't see this image."
    assert await _read_tool(deps).function(_ctx(deps), "logo.png", limit=5) == "TEXT-STUB"
    deps.sandbox.file_read_bytes.assert_not_awaited()


@pytest.mark.anyio
async def test_oversized_image_falls_back_to_text(tmp_path: Path) -> None:
    deps = _deps(tmp_path, model_id=VISION_MODEL, vision=True, results=[])
    deps.sandbox.file_read_bytes = AsyncMock(return_value="File too large to return as an image: 9 bytes.")
    out = await _read_tool(deps).function(_ctx(deps), "logo.png")
    assert out == "TEXT-STUB"
    deps.sandbox.file_read.assert_awaited_once()

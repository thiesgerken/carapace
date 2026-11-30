from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from ..security.context import ApprovalSource, ApprovalVerdict


class SentFileInfo(BaseModel):
    """A file the agent exposed to the user via ``send_file``, persisted server-side."""

    file_id: str
    name: str
    mime: str
    size: int


class CapturedStream(BaseModel):
    """One output stream of an exec as the client shows it, cut to the tool output limit."""

    text: str
    # Characters cut from the end, so the client can say the text is incomplete.
    omitted_chars: int


class ExecStreams(BaseModel):
    """A finished exec's output streams apart, for the client; the agent reads them joined."""

    stdout: CapturedStream
    stderr: CapturedStream
    # The sentences the agent's text adds below the streams: processes killed, where a long output was saved.
    notes: list[str]


@dataclass(frozen=True, slots=True)
class ToolResult:
    """Structured result passed through ``tool_result_callback``."""

    tool: str
    output: str
    exit_code: int = 0
    # The carapace id of the call's card. Only the session layer knows it: it looks it up by
    # ``model_tool_call_id``, since parallel calls finish in any order.
    tool_id: str | None = None
    # Provider tool-call id from the model history (``ctx.tool_call_id``). Distinct from ``tool_id``
    # (a carapace UUID), it is the only reliable link back to the model's ToolReturnPart — used to
    # surface compaction annotations on the right tool row, and the client's link to the streamed call.
    model_tool_call_id: str | None = None
    files: tuple[SentFileInfo, ...] = field(default_factory=tuple)
    # Only on an exec whose command finished. ``output`` stays the agent's text.
    streams: ExecStreams | None = None
    # Only on a read_skill that read the skill: mkSkill's icon for its card. Never part of ``output``.
    skill_icon: str | None = None
    # Wall-clock time from the call's record to its result. Only the session layer measures it, like ``tool_id``.
    duration_ms: int | None = None


# The last argument is the model's id for the call (``tool_call_id``), ``None`` for calls the model
# did not make. Deps is a pydantic model, so this stays a Callable rather than a Protocol.
# (tool, args, detail, approval_source, approval_verdict, approval_explanation, tool_call_id, approval_comment)
type ToolCallCallback = Callable[
    [str, dict[str, Any], str, ApprovalSource | None, ApprovalVerdict | None, str | None, str | None, str | None],
    None,
]


def normalize_optional_tool_label(value: Any) -> str | None:
    """Return a cleaned tool label string, or ``None`` when the value is not meaningful."""
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    if trimmed.lower() in {"null", "none"}:
        return None
    return trimmed


def normalize_tool_call_args(tool: str, args: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize serialized tool-call args for transport and persistence."""
    normalized = dict(args)
    if tool == "exec":
        normalized["title"] = normalize_optional_tool_label(normalized.get("title"))
    return normalized

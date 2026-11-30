"""Engine-mode event subscriber that bridges SessionEngine events to Matrix messages."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from loguru import logger

from ...models.session import SessionBudget
from ...models.tooling import ToolResult
from ...span_names import SKILL_BUILD_WAIT_SPAN
from ...spans import SpanNotice
from ...usage import LlmContextStatus, LlmRequestState, LlmSource
from ...ws_models import ApprovalRequest, ToolCallStream, TurnUsage
from .approval import (
    TYPING_INTERVAL,
    PendingApproval,
    PendingCredentialApproval,
    PendingDomainApproval,
)
from .formatting import format_approval_request, format_domain_escalation

if TYPE_CHECKING:
    from .channel import MatrixChannel


class MatrixSubscriber:
    """Bridges ``SessionEngine`` events to Matrix messages for a room."""

    def __init__(self, channel: MatrixChannel, room_id: str) -> None:
        self._channel = channel
        self._room_id = room_id
        self._typing_task: asyncio.Task[None] | None = None
        self._stream_buffer = ""
        self._stream_event_id: str | None = None
        self._stream_last_len = 0
        # event_id → tool_call_id (for reaction-based approval)
        self._approval_events: dict[str, str] = {}
        # event_id → request_id (for reaction-based domain approval)
        self._domain_events: dict[str, str] = {}
        # event_id → request_id (for reaction-based credential approval)
        self._credential_events: dict[str, str] = {}

    def _start_typing(self) -> None:
        if self._typing_task is None or self._typing_task.done():
            self._typing_task = asyncio.create_task(self._typing_loop())
            self._channel._background_tasks.add(self._typing_task)
            self._typing_task.add_done_callback(self._channel._background_tasks.discard)

    def _stop_typing(self) -> None:
        if self._typing_task and not self._typing_task.done():
            self._typing_task.cancel()
            self._typing_task = None
        t = asyncio.ensure_future(self._channel._send_typing(self._room_id, False))
        self._channel._background_tasks.add(t)
        t.add_done_callback(self._channel._background_tasks.discard)

    async def _typing_loop(self) -> None:
        try:
            await self._channel._send_typing(self._room_id, True)
            while True:
                await asyncio.sleep(TYPING_INTERVAL - 1)
                await self._channel._send_typing(self._room_id, True)
        except asyncio.CancelledError:
            pass

    async def on_user_message(self, content: str, *, from_self: bool, attachments: list[Any] | None = None) -> None:
        if from_self:
            return  # Matrix client already shows the sender's own message
        # Cross-channel message (e.g. from web UI) — forward to the room
        parts: list[str] = []
        if content:
            parts.append(content)
        for att in attachments or []:
            parts.append(f"📎 {att.name} (`{att.path}`)")
        if not parts:
            return
        await self._channel._send_text(self._room_id, "💬 " + "\n".join(parts))

    async def on_tool_call(
        self,
        tool: str,
        args: dict[str, Any],
        detail: str,
        approval_source: str | None = None,
        approval_verdict: str | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
        tool_call_id: str | None = None,
        approval_comment: str | None = None,
    ) -> None:
        logger.debug(f"Matrix [{self._room_id}] tool call: {tool}({args}) — {detail}")
        if self._channel._verbose.get(self._room_id, True):
            args_brief = json.dumps(args, default=str)
            notice = f"🔧 `{tool}({args_brief})`" + (f" {detail}" if detail else "")
            if approval_comment:
                notice += f"\n💬 Sentinel to the agent: {approval_comment}"
            await self._channel._send_notice(self._room_id, notice)

    async def on_tool_result(self, result: ToolResult) -> None:
        if self._channel._verbose.get(self._room_id, True):
            # Truncate long results to keep Matrix messages manageable
            preview = result.output[:500] + ("…" if len(result.output) > 500 else "")
            notice = f"📎 `{result.tool}` result:\n```\n{preview}\n```"
            await self._channel._send_notice(self._room_id, notice)

    async def on_tool_call_stream(self, msg: ToolCallStream) -> None:
        pass  # Matrix shows a call once it runs, in on_tool_call

    _STREAM_EDIT_THRESHOLD = 200  # min chars between edits

    async def on_token(self, content: str) -> None:
        self._stream_buffer += content
        if len(self._stream_buffer) - self._stream_last_len < self._STREAM_EDIT_THRESHOLD:
            return
        text = self._stream_buffer.rstrip()
        if not text:
            return
        self._stream_last_len = len(self._stream_buffer)
        if self._stream_event_id is None:
            self._stream_event_id = await self._channel._send_notice(self._room_id, text)
        else:
            await self._channel._edit_message(self._room_id, self._stream_event_id, text)

    async def on_thinking_token(self, content: str) -> None:
        pass  # Thinking content not displayed in Matrix

    async def on_llm_activity(self, activity: LlmRequestState | None) -> None:
        pass

    async def on_llm_context(self, role: LlmSource, request_id: str, status: LlmContextStatus) -> None:
        pass

    async def on_span(self, notice: SpanNotice) -> None:
        # Only `read_skill` waits for a build. Profile syncs also run on every sandbox start, where
        # nothing waits for them, so they are not announced.
        build_wait = (notice.kind, notice.name, notice.status) == ("skill", SKILL_BUILD_WAIT_SPAN, "running")
        if build_wait and self._channel._verbose.get(self._room_id, True):
            await self._channel._send_notice(self._room_id, "⏳ Waiting for the skill build…")

    async def on_status(
        self,
        *,
        agent_running: bool,
        usage: TurnUsage | None,
        llm_activity: LlmRequestState | None,
        budget: SessionBudget,
    ) -> None:
        pass

    async def on_done(
        self,
        content: str,
        usage: TurnUsage,
        *,
        turn_id: str,
        thinking: str | None = None,
        final_status: str | None = None,
    ) -> None:
        if not content.strip():
            # A turn may end without an answer; neither blank a streamed message nor post an empty one.
            await self._channel._send_notice(self._room_id, "No answer from the agent.")
        elif self._stream_event_id is not None:
            await self._channel._edit_message(
                self._room_id,
                self._stream_event_id,
                content,
                msgtype="m.text",
            )
        else:
            await self._channel._send_text(self._room_id, content)
        self._stream_event_id = None
        self._stream_buffer = ""
        self._stream_last_len = 0
        self._stop_typing()

    async def on_error(self, detail: str, *, turn_id: str | None = None, traceback: str | None = None) -> None:
        self._stream_buffer = ""
        self._stream_last_len = 0
        self._stream_event_id = None
        self._stop_typing()
        await self._channel._send_text(self._room_id, f"Error: {detail}")

    async def on_cancelled(self, *, turn_id: str) -> None:
        self._stream_buffer = ""
        self._stream_last_len = 0
        self._stream_event_id = None
        self._stop_typing()
        # no message needed — handled by the /stop command

    async def on_approval_request(self, req: ApprovalRequest) -> None:
        text = format_approval_request(req)
        event_id = await self._channel._send_text(self._room_id, text)
        if event_id:
            self._approval_events[event_id] = req.tool_call_id
            # Also register in the channel-level pending maps for reaction handling
            pending = PendingApproval(event_id, req.tool_call_id)
            self._channel._pending_approvals[event_id] = pending
            self._channel._room_pending[self._room_id] = pending

    async def on_domain_access_approval_request(self, request_id: str, domain: str, command: str) -> None:
        explanation = ""  # not available at this level
        text = format_domain_escalation(domain, command, explanation)
        event_id = await self._channel._send_text(self._room_id, text)
        if event_id:
            self._domain_events[event_id] = request_id
            pending = PendingDomainApproval(event_id)
            self._channel._pending_domain_approvals[event_id] = pending
            self._channel._room_pending[self._room_id] = pending

    async def on_git_push_approval_request(
        self, request_id: str, ref: str, explanation: str, changed_files: list[str]
    ) -> None:
        parts = [f"📦 **Git Push Request** — ref: `{ref}`"]
        if explanation:
            parts.append(f"**Reason:** {explanation}")
        if changed_files:
            file_list = ", ".join(f"`{f}`" for f in changed_files[:20])
            parts.append(f"**Changed files:** {file_list}")
        parts.append("\nReact ✅ or type `/allow` / `/yes` to allow.\nReact ❌ or type `/deny` / `/no` to deny.")
        text = "\n".join(parts)
        event_id = await self._channel._send_text(self._room_id, text)
        if event_id:
            self._domain_events[event_id] = request_id
            pending = PendingDomainApproval(event_id)
            self._channel._pending_domain_approvals[event_id] = pending
            self._channel._room_pending[self._room_id] = pending

    async def on_credential_info(
        self,
        vault_path: str,
        name: str,
        detail: str,
        approval_source: str | None = None,
        approval_verdict: str | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
    ) -> None:
        logger.debug(f"Matrix [{self._room_id}] credential: {vault_path} {detail}")
        if self._channel._verbose.get(self._room_id, True):
            display = name or vault_path
            notice = f"🔑 `{display}` {detail}"
            await self._channel._send_notice(self._room_id, notice)

    async def on_credential_approval_request(
        self,
        request_id: str,
        vault_paths: list[str],
        names: list[str],
        descriptions: list[str],
        domains: list[str],
        explanation: str,
    ) -> None:
        parts = ["🔑 **Access Request**" if domains else "🔑 **Credential Request**"]
        if domains:
            parts.append("Domains:")
            parts.extend(f"- `{domain}`" for domain in domains)
        if domains and names:
            parts.append("Credentials:")
        for name, desc in zip(names, descriptions, strict=False):
            line = f"- `{name}`"
            if desc:
                line += f" — {desc}"
            parts.append(line)
        if explanation:
            parts.append(f"\n_{explanation}_")
        parts.append("\nReact ✅ or type `/allow` / `/yes` to allow.\nReact ❌ or type `/deny` / `/no` to deny.")
        text = "\n".join(parts)
        event_id = await self._channel._send_text(self._room_id, text)
        if event_id:
            self._credential_events[event_id] = request_id
            pending = PendingCredentialApproval(event_id, request_id)
            self._channel._pending_credential_approvals[event_id] = pending
            self._channel._room_pending[self._room_id] = pending

    async def on_title_update(self, title: str, usage: TurnUsage | None = None) -> None:
        pass  # Matrix rooms have their own titles

    async def on_domain_info(
        self,
        domain: str,
        detail: str,
        approval_source: str | None = None,
        approval_verdict: str | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
    ) -> None:
        logger.debug(f"Matrix [{self._room_id}] domain: {domain} {detail}")
        if self._channel._verbose.get(self._room_id, True):
            notice = f"🌐 `{domain}` {detail}"
            await self._channel._send_notice(self._room_id, notice)

    async def on_git_push_info(
        self,
        ref: str,
        decision: str,
        detail: str,
        approval_source: str | None = None,
        approval_verdict: str | None = None,
        approval_explanation: str | None = None,
        tool_id: str | None = None,
        parent_tool_id: str | None = None,
        approval_comment: str | None = None,
    ) -> None:
        logger.debug(f"Matrix [{self._room_id}] git_push: {ref} {decision} {detail}")
        if self._channel._verbose.get(self._room_id, True):
            notice = f"📦 `{ref}` {detail}"
            if approval_comment:
                notice += f"\n💬 Sentinel to the agent: {approval_comment}"
            await self._channel._send_notice(self._room_id, notice)

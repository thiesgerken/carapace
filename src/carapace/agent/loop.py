"""Channel-agnostic agent turn runner.

Separates the core agent/approval loop from transport-specific code
(the WebSocket).  Callers inject two async callbacks:

- ``send_approval_request`` — called for each tool call held at the autonomy limit,
  passing the structured :class:`~carapace.ws_models.ApprovalRequest`.
- ``collect_approvals`` — called with the set of pending ``tool_call_id``
  strings; must return a mapping of id → ``True`` (approved) or a
  :class:`~pydantic_ai.ToolDenied` instance.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any

from pydantic_ai import DeferredToolRequests, DeferredToolResults, RunContext, ToolDenied, capture_run_messages
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    ModelRequest,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.usage import RunUsage, UsageLimits

from ..security.context import (
    AgentResponseEntry,
    UserMessageEntry,
)
from ..usage import ProviderCostCapability, split_provider_compaction_usage
from ..ws_models import ApprovalRequest, FinalStatus, ToolCallStream
from .autonomy import resolve_user_approvals
from .deps import Deps, TaskDone, TaskFailed
from .tool_stream import ToolCallStreamer
from .tools import TASK_DONE_TOOL, TASK_FAILED_TOOL, create_agent


@dataclass
class StackedPrompts(AbstractCapability[Any]):
    """Puts a turn's further starting messages into its first request, one user prompt part each.

    ``Agent.run`` takes a single prompt, and a request appended to the history instead would be merged
    into a trailing one (an unattended turn's ``task_done`` return). This only ever appends to the
    newest request, before its first model call, so every earlier request stays as it was sent and
    the cached prefix holds.
    """

    prompts: list[str] = field(default_factory=list)

    async def before_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        if self.prompts:
            request = ctx.messages[-1]
            assert isinstance(request, ModelRequest)
            stacked = replace(request, parts=[*request.parts, *(UserPromptPart(content=p) for p in self.prompts)])
            # The run's messages persist; the request context's are what this model call sends.
            ctx.messages[-1] = stacked
            request_context.messages[-1] = stacked
            self.prompts = []
        return request_context


async def run_agent_turn(
    prompts: list[str],
    deps: Deps,
    message_history: list[Any],
    send_approval_request: Callable[[ApprovalRequest], Awaitable[None]],
    collect_approvals: Callable[[set[str]], Awaitable[dict[str, bool | ToolDenied]]],
    on_token: Callable[[str], Awaitable[None]] | None = None,
    on_thinking_token: Callable[[str], Awaitable[None]] | None = None,
    on_tool_call_stream: Callable[[ToolCallStream], Awaitable[None]] | None = None,
    on_assistant_text: Callable[[str], Awaitable[None]] | None = None,
    on_messages_snapshot: Callable[[list[Any]], None] | None = None,
    before_llm_call: Callable[[], None] | None = None,
    get_usage_limits: Callable[[], UsageLimits | None] | None = None,
) -> tuple[list[Any], str, str, FinalStatus | None]:
    """Run one full agent turn on *prompts*, the user messages it starts with, handling approval loops.

    Returns ``(updated_message_history, output_text, thinking_text, final_status)``.
    The caller is responsible for persisting history and delivering the output
    to the user.
    """
    for prompt in prompts:
        deps.security.append(UserMessageEntry(content=prompt))
    first_prompt, *stacked_prompts = prompts

    agent = create_agent(deps)
    current_thinking_parts: list[str] = []
    # Text the model emits before a tool call is intermediate narration; we flush it as its own
    # assistant segment so it persists at its real position (between tool groups), not lumped into
    # the final answer at turn end. Trailing text (no tool after it) is the final output and is
    # handled by the caller — it is never flushed here.
    current_text_parts: list[str] = []
    last_thinking = ""

    async def _flush_text_segment() -> None:
        if not current_text_parts:
            return
        segment = "".join(current_text_parts)
        current_text_parts.clear()
        if not segment.strip():
            return
        # Logged before the tool call it precedes is gated, so the sentinel reads what the agent told
        # the user about it.
        deps.security.append(AgentResponseEntry(text=segment))
        if on_assistant_text is not None:
            await on_assistant_text(segment)

    async def _stream_handler(_ctx: Any, events: Any) -> None:
        # Output tools are the turn's answer, not an action to show as a call.
        streamer = (
            ToolCallStreamer(on_tool_call_stream, skip_tools=frozenset({TASK_DONE_TOOL, TASK_FAILED_TOOL}))
            if on_tool_call_stream is not None
            else None
        )
        try:
            async for event in events:
                if streamer is not None:
                    await streamer.handle(event)
                if isinstance(event, PartStartEvent) and isinstance(event.part, ToolCallPart):
                    await _flush_text_segment()
                elif isinstance(event, PartStartEvent) and isinstance(event.part, ThinkingPart) and event.part.content:
                    current_thinking_parts.append(event.part.content)
                    if on_thinking_token is not None:
                        await on_thinking_token(event.part.content)
                elif (
                    isinstance(event, PartDeltaEvent)
                    and isinstance(event.delta, ThinkingPartDelta)
                    and event.delta.content_delta
                ):
                    current_thinking_parts.append(event.delta.content_delta)
                    if on_thinking_token is not None:
                        await on_thinking_token(event.delta.content_delta)
                elif isinstance(event, PartStartEvent) and isinstance(event.part, TextPart) and event.part.content:
                    current_text_parts.append(event.part.content)
                    if on_token is not None:
                        await on_token(event.part.content)
                elif isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
                    current_text_parts.append(event.delta.content_delta)
                    if on_token is not None:
                        await on_token(event.delta.content_delta)
        finally:
            if streamer is not None:
                await streamer.abort_open_calls()

    if before_llm_call is not None:
        before_llm_call()
    current_thinking_parts.clear()
    current_text_parts.clear()
    usage_limits = get_usage_limits() if get_usage_limits is not None else None
    provider_cost = ProviderCostCapability()
    with _snapshot_on_failure(on_messages_snapshot):
        result = await agent.run(
            first_prompt,
            deps=deps,
            message_history=message_history or None,
            event_stream_handler=_stream_handler,
            usage_limits=usage_limits,
            capabilities=[provider_cost, StackedPrompts(stacked_prompts)],
        )
    last_thinking = "".join(current_thinking_parts)
    _record_usage(deps, result.usage, provider_cost)
    messages = result.all_messages()
    if on_messages_snapshot is not None:
        on_messages_snapshot(list(messages))

    while isinstance(result.output, DeferredToolRequests):
        requests = result.output
        deferred_results = DeferredToolResults()

        for call in requests.approvals:
            args = call.args if isinstance(call.args, dict) else json.loads(call.args or "{}")
            meta = requests.metadata.get(call.tool_call_id, {})
            await send_approval_request(
                ApprovalRequest(
                    tool_call_id=call.tool_call_id,
                    tool=meta.get("tool", call.tool_name),
                    args=args,
                    explanation=meta.get("explanation", ""),
                )
            )

        # Only the autonomy limit asks the user about a tool call. "Continue" is no verdict on the call
        # itself, so the sentinel's action log gets no user decision for it.
        deferred_results.approvals.update(
            resolve_user_approvals(
                deps.autonomy,
                await collect_approvals({call.tool_call_id for call in requests.approvals}),
                deps.session_state.budget.autonomous_tool_calls,
            )
        )

        if before_llm_call is not None:
            before_llm_call()
        current_thinking_parts.clear()
        # The just-finished sub-run ended in a deferred-tool request, not the final answer, so any
        # text it buffered is intermediate narration (e.g. emitted after its last tool call) — flush
        # it before the next run instead of dropping it.
        await _flush_text_segment()
        usage_limits = get_usage_limits() if get_usage_limits is not None else None
        provider_cost = ProviderCostCapability()
        with _snapshot_on_failure(on_messages_snapshot):
            result = await agent.run(
                deps=deps,
                message_history=messages,
                deferred_tool_results=deferred_results,
                event_stream_handler=_stream_handler,
                usage_limits=usage_limits,
                capabilities=[provider_cost],
            )
        last_thinking = "".join(current_thinking_parts)
        _record_usage(deps, result.usage, provider_cost)
        messages = result.all_messages()
        if on_messages_snapshot is not None:
            on_messages_snapshot(list(messages))

    output_text: str | None = None
    final_status: FinalStatus | None = None
    if result.output is None:
        output_text = ""
    elif isinstance(result.output, str):
        output_text = result.output
    elif isinstance(result.output, TaskDone):
        output_text = result.output.result
        final_status = "success"
    elif isinstance(result.output, TaskFailed):
        output_text = result.output.problem
        final_status = "warning"

    if output_text is not None:
        if output_text.strip():
            deps.security.append(AgentResponseEntry(text=output_text))
        return messages, output_text, last_thinking, final_status

    output = f"Unexpected agent output type: {type(result.output).__name__}"
    return messages, output, last_thinking, None


def _record_usage(deps: Deps, usage: RunUsage, provider_cost: ProviderCostCapability) -> None:
    own, compaction = split_provider_compaction_usage(usage)
    deps.usage_tracker.record(deps.agent_model_id, "agent", own, cost_usd=provider_cost.total_usd)
    if compaction is not None:
        deps.usage_tracker.record(deps.agent_model_id, "compaction", compaction)


@contextmanager
def _snapshot_on_failure(on_messages_snapshot: Callable[[list[Any]], None] | None) -> Generator[None]:
    """Hand the run's messages so far to *on_messages_snapshot* when the run raises or is cancelled.

    Without this the steps a run completed before failing (model responses, tool results) are lost
    with it, and the next turn cannot continue from them. A response cut off mid-stream stays in, as
    ``state="interrupted"``; the turn's failure handling closes its open calls with synthetic results.
    """
    with capture_run_messages() as run_messages:
        try:
            yield
        except BaseException:
            if on_messages_snapshot is not None and run_messages:
                on_messages_snapshot(list(run_messages))
            raise

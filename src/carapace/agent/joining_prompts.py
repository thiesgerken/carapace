"""User messages that join a turn's next request: its further starting messages, and those handed over to it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestContext


@dataclass
class JoiningPrompts(AbstractCapability[Any]):
    """Appends user messages to the newest request before it is sent, one user prompt part each.

    On the first request these are the turn's starting messages after its first (``Agent.run`` takes a
    single prompt, and a request appended to the history instead would be merged into a trailing one,
    such as an unattended turn's ``task_done`` return). On every request, including the first of a run
    after deferred approvals, *hand_over* gives the messages the user wants the agent to read now; they
    join the request with the tool returns they follow.

    Only the newest request changes, before it is sent, so every earlier request stays as it was sent
    and the cached prefix holds. It has to be the agent's first capability: the ones after it (in-run
    compaction, the request log) must see the request whole, and a compaction that fails must leave
    every message in the history the failed turn saves.
    """

    stacked: list[str] = field(default_factory=list)
    hand_over: Callable[[], list[str]] | None = None
    # Saves the text the model wrote since its last tool call. Another request follows, so it was no final
    # answer, and a message handed over now has to come after it in the transcript.
    save_narration: Callable[[], Awaitable[None]] | None = None

    async def before_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        if self.save_narration is not None:
            await self.save_narration()
        # No await between taking the messages and putting them into the request: a Stop in between would lose
        # them from the history while the transcript and the queue already moved on.
        prompts = [*self.stacked, *(self.hand_over() if self.hand_over is not None else [])]
        self.stacked = []
        if prompts:
            request = ctx.messages[-1]
            assert isinstance(request, ModelRequest)
            joined = replace(request, parts=[*request.parts, *(UserPromptPart(content=p) for p in prompts)])
            # The run's messages persist; the request context's are what this model call sends.
            ctx.messages[-1] = joined
            request_context.messages[-1] = joined
        return request_context

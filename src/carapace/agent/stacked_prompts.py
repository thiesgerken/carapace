"""The user messages a turn starts with after its first, in the turn's first request."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestContext


@dataclass
class StackedPrompts(AbstractCapability[Any]):
    """Puts a turn's further starting messages into its first request, one user prompt part each.

    ``Agent.run`` takes a single prompt, and a request appended to the history instead would be merged
    into a trailing one (an unattended turn's ``task_done`` return). This only ever appends to the
    newest request, before its first model call, so every earlier request stays as it was sent and
    the cached prefix holds. It has to be the agent's first capability: the ones after it (in-run
    compaction, the request log) must see the request whole, and a compaction that fails must leave
    every message in the history the failed turn saves.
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

from __future__ import annotations

from dataclasses import dataclass

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import SystemPromptPart
from pydantic_ai.models import ModelRequestContext

from .deps import Deps


@dataclass
class SecurityMessageCapability(AbstractCapability[Deps]):
    """Hands the agent what the security gate has to tell it as system messages: the sentinel's comments
    on allowed operations, and the report on an exec's boundary requests that failed without the command
    learning why.

    The messages go into the request that carries the tool results, in the system voice: tool output
    is untrusted and could forge one, and a user prompt part would read as the user speaking.
    """

    async def before_model_request(
        self, ctx: RunContext[Deps], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        for message in ctx.deps.security.take_messages_for_agent():
            ctx.enqueue(SystemPromptPart(message))
        return request_context

"""Transcript and model-history helpers for session branching."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryFeedbackPart,
    RetryInfo,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from ..security.context import SENTINEL_VERDICT_TOOL
from ..ws_models import Attachment
from .attachments import augment_prompt

# Proxy, git push and credential decisions are recorded as ``tool_call`` events so they render as
# tool calls (nested under the agent tool that triggered them, when there is one), but nothing ever
# answers them with a ``tool_result``.
_ACCESS_DECISION_TOOLS = frozenset({"proxy_domain", "git_push", "credential_access"})


# Parts that answer the model's previous response within a turn.
_ANSWERS_TO_THE_MODEL = (ToolReturnPart, RetryFeedbackPart)


@dataclass(frozen=True, slots=True)
class CompletedEventTurn:
    start_event_index: int
    end_event_index: int


def awaits_tool_result(event: dict[str, Any]) -> bool:
    """Whether *event* is a tool call that stays open until a ``tool_result`` answers it.

    Access decisions are never answered, and denied calls never run, so a turn ending early
    leaves neither of them unfinished.
    """
    return (
        event.get("role") == "tool_call"
        and event.get("tool") not in _ACCESS_DECISION_TOOLS
        and event.get("approval_verdict") != "deny"
    )


def is_user_message_event(event: dict[str, Any]) -> bool:
    return event.get("role") == "user" and isinstance(event.get("content"), str)


def turn_start_indexes(events: list[dict[str, Any]]) -> list[int]:
    """Indexes of the user events that start a turn.

    A turn's user messages share its turn id: those it starts with and those handed to it while it
    runs. Any other user event starts a turn: one with a new id, including the first after a turn a
    restart cut off before its end, and one without an id (written before turns had ids).
    """
    starts: list[int] = []
    open_turn_id: str | None = None
    for index, event in enumerate(events):
        if not is_user_message_event(event):
            continue
        turn_id = event.get("turn_id")
        if turn_id is None or turn_id != open_turn_id:
            starts.append(index)
        open_turn_id = turn_id
    return starts


def is_turn_terminal_event(event: dict[str, Any]) -> bool:
    """A turn ends at its final assistant answer or at the error that ended it early.

    Partial assistant events are intermediate narration inside a turn, never its end.
    """
    match event.get("role"):
        case "error":
            return True
        case "assistant":
            return not event.get("partial")
        case _:
            return False


def completed_event_turns(events: list[dict[str, Any]]) -> list[CompletedEventTurn]:
    turns: list[CompletedEventTurn] = []
    starts = set(turn_start_indexes(events))
    start_event_index: int | None = None

    for index, event in enumerate(events):
        if index in starts:
            start_event_index = index
        elif is_turn_terminal_event(event) and start_event_index is not None:
            turns.append(CompletedEventTurn(start_event_index=start_event_index, end_event_index=index))
            start_event_index = None

    return turns


def starts_model_turn(message: ModelMessage) -> bool:
    """A turn starts at a request with user prompts and no tool returns or retry feedback.

    Messages handed to a running turn ride in the request that answers the model's last response: the one
    with the tool returns they follow, or the feedback pydantic-ai sends back on a response without usable
    output.
    """
    return (
        isinstance(message, ModelRequest)
        and any(isinstance(part, UserPromptPart) and isinstance(part.content, str) for part in message.parts)
        and not any(isinstance(part, _ANSWERS_TO_THE_MODEL) for part in message.parts)
    )


def completed_model_turn_end_indexes(messages: list[ModelMessage]) -> list[int]:
    turn_end_indexes: list[int] = []
    current_turn_start: int | None = None

    for index, message in enumerate(messages):
        if not starts_model_turn(message):
            continue
        if (
            current_turn_start is not None
            and index - 1 > current_turn_start
            and is_terminal_history_message(messages[index - 1])
        ):
            turn_end_indexes.append(index - 1)
        current_turn_start = index

    if (
        current_turn_start is not None
        and len(messages) - 1 > current_turn_start
        and is_terminal_history_message(messages[-1])
    ):
        turn_end_indexes.append(len(messages) - 1)

    return turn_end_indexes


def is_terminal_history_message(message: ModelMessage) -> bool:
    if isinstance(message, ModelResponse):
        return True
    if not isinstance(message, ModelRequest):
        return False
    # Output tool returns end a turn: the unattended agent's task_done/task_failed and, in the
    # sentinel's shadow conversation, the verdict that ends an evaluation. A retried one sends the
    # model back for another answer, so the turn goes on.
    return any(
        isinstance(part, ToolReturnPart)
        and part.outcome == "success"
        and part.tool_name in {"task_done", "task_failed", SENTINEL_VERDICT_TOOL}
        for part in message.parts
    )


def history_for_completed_turn_count(messages: list[ModelMessage], turn_count: int) -> list[ModelMessage]:
    if turn_count <= 0:
        return []

    turn_end_indexes = completed_model_turn_end_indexes(messages)
    if not turn_end_indexes:
        return []

    capped_turn_count = min(turn_count, len(turn_end_indexes))
    return messages[: turn_end_indexes[capped_turn_count - 1] + 1]


def rebuild_model_history_from_events(events: list[dict[str, Any]]) -> list[ModelMessage]:
    """Reconstruct an uncompacted model history from the (append-only) event transcript.

    The inverse of the message→event projection, used by ``/uncompact``. Faithful in content and
    order, pairing tool calls to returns by ``tool_id``. Lossy only where events do not record the
    detail: thinking parts are dropped (events never stored them; compaction drops them anyway) and
    each part becomes its own message rather than regrouping into the original turn. Only a turn's
    further user messages regroup: they join the request before them (its first message's, or the tool
    returns they were handed over after), so they never start a turn of their own.
    Non-conversational events (approvals, …) are skipped.
    """
    turn_starts = set(turn_start_indexes(events))
    paired_tool_ids = {e.get("tool_id") for e in events if e.get("role") == "tool_result"}
    # Provider tool-call ids ride only on tool_result events; map them back onto the paired call so
    # both the call and the return carry the model's id (not the carapace UUID), keeping tool pairing
    # intact on the next agent turn after /uncompact.
    provider_id_by_tool = {
        e["tool_id"]: e["model_tool_call_id"]
        for e in events
        if e.get("role") == "tool_result" and e.get("tool_id") and e.get("model_tool_call_id")
    }
    messages: list[ModelMessage] = []
    for index, event in enumerate(events):
        role = event.get("role")
        if role == "user":
            content = event.get("content")
            if isinstance(content, str):
                # Live history feeds the model the augmented prompt (attachment preamble + text);
                # the event stores only the raw text, so re-augment from persisted attachments.
                attachments = event.get("attachments")
                if isinstance(attachments, list) and attachments:
                    content = augment_prompt(content, [Attachment.model_validate(a) for a in attachments])
                prompt = UserPromptPart(content=content)
                if index in turn_starts:
                    messages.append(ModelRequest(parts=[prompt]))
                elif messages and isinstance(last := messages[-1], ModelRequest):
                    messages[-1] = replace(last, parts=[*last.parts, prompt])
                else:
                    # Handed over after a reply without usable output: pydantic-ai answered that reply with
                    # feedback the events don't record. Restore it, so the message stays inside its turn.
                    messages.append(ModelRequest(parts=[_no_output_feedback(), prompt]))
        elif role in {"assistant", "error"}:
            # A failed turn's error is part of the model history too (as the turn's final response),
            # so the model knows on the next turn that the previous one did not complete.
            content = event.get("content")
            if isinstance(content, str) and content:
                messages.append(ModelResponse(parts=[TextPart(content=content)]))
        elif role == "tool_call":
            tool_id = event.get("tool_id")
            if not isinstance(tool_id, str) or tool_id not in paired_tool_ids:
                continue  # unpaired (denied / incomplete) call — skip to keep call/return matched
            args = event.get("args") if isinstance(event.get("args"), dict) else {}
            call_id = provider_id_by_tool.get(tool_id, tool_id)
            messages.append(
                ModelResponse(parts=[ToolCallPart(tool_name=event.get("tool") or "", args=args, tool_call_id=call_id)])
            )
        elif role == "tool_result":
            tool_id = event.get("tool_id")
            if not isinstance(tool_id, str):
                continue
            result = event.get("result")
            call_id = provider_id_by_tool.get(tool_id, tool_id)
            messages.append(
                ModelRequest(
                    parts=[
                        ToolReturnPart(
                            tool_name=event.get("tool") or "",
                            content=result if isinstance(result, str) else str(result),
                            tool_call_id=call_id,
                        )
                    ]
                )
            )
    return messages


def _no_output_feedback() -> RetryFeedbackPart:
    # What pydantic-ai tells an unattended agent whose reply has no output tool call.
    return RetryFeedbackPart(content="Please include your response in a tool call.", retry=RetryInfo(cause="no_output"))


def normalize_unattended_output_history(messages: list[ModelMessage]) -> list[ModelMessage]:
    """Rewrite unattended task output tools into plain assistant text for attended forks."""
    normalized: list[ModelMessage] = []
    index = 0

    while index < len(messages):
        current = messages[index]
        next_message = messages[index + 1] if index + 1 < len(messages) else None

        if isinstance(current, ModelResponse):
            tool_call_parts = [part for part in current.parts if isinstance(part, ToolCallPart)]
            other_parts = [part for part in current.parts if not isinstance(part, ToolCallPart | ThinkingPart)]
            if (
                len(tool_call_parts) == 1
                and not other_parts
                and tool_call_parts[0].tool_name in {"task_done", "task_failed"}
                and isinstance(next_message, ModelRequest)
                and any(
                    isinstance(part, ToolReturnPart)
                    and part.outcome == "success"
                    and part.tool_name == tool_call_parts[0].tool_name
                    and part.tool_call_id == tool_call_parts[0].tool_call_id
                    for part in next_message.parts
                )
            ):
                content = task_output_text(tool_call_parts[0])
                if content is not None:
                    normalized.append(replace(current, parts=[TextPart(content=content)]))
                    index += 2
                    continue

        normalized.append(current)
        index += 1

    return normalized


def task_output_text(part: ToolCallPart) -> str | None:
    args = part.args if isinstance(part.args, dict) else None
    if args is None:
        return None
    if part.tool_name == "task_done":
        value = args.get("result")
    elif part.tool_name == "task_failed":
        value = args.get("problem")
    else:
        return None
    return value if isinstance(value, str) and value else None

"""What the running model request has streamed that no event holds yet."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..ws_models import ToolCallDelta, ToolCallEnd, ToolCallStart, ToolCallStream


@dataclass
class _OpenCall:
    tool: str
    args_text: str = ""


@dataclass
class LiveStream:
    """The streamed output of a turn's running model request that a client cannot load from the history.

    Clients build it from the stream messages they receive, so one that connects in the middle gets it sent
    again. It is reset wherever the text reaches the event log or the client closes the bubble it shows it
    in, so a replay never repeats what the history has. Bounded by one model response.
    """

    # Text no assistant event holds yet: narration until the next tool call or model request
    # saves it, or the final answer.
    text: str = ""
    # The request whose thinking is the bubble a client still appends to; its text is kept per request.
    open_thinking_request_id: str | None = None
    # Tool calls the model is still writing, by call id.
    open_calls: dict[str, _OpenCall] = field(default_factory=dict)

    def add_text(self, chunk: str) -> None:
        self.text += chunk
        # Clients close the thinking bubble at the first text after it.
        self.open_thinking_request_id = None

    def add_thinking(self, request_id: str) -> None:
        self.open_thinking_request_id = request_id

    def text_saved(self) -> None:
        self.text = ""

    def track_call(self, msg: ToolCallStream) -> None:
        match msg:
            case ToolCallStart():
                self.open_calls[msg.tool_call_id] = _OpenCall(msg.tool)
                # Clients close the thinking bubble when a call's card follows it.
                self.open_thinking_request_id = None
            case ToolCallDelta():
                if (call := self.open_calls.get(msg.tool_call_id)) is not None:
                    call.args_text += msg.args_delta
            case ToolCallEnd():
                # From here on the call's card only waits for the executed call, which connecting clients
                # get from the history.
                self.open_calls.pop(msg.tool_call_id, None)

    def open_call_messages(self) -> list[ToolCallStream]:
        """The messages that bring a client's cards of the calls being written up to date."""
        messages: list[ToolCallStream] = []
        for tool_call_id, call in self.open_calls.items():
            messages.append(ToolCallStart(tool_call_id=tool_call_id, tool=call.tool))
            if call.args_text:
                messages.append(ToolCallDelta(tool_call_id=tool_call_id, args_delta=call.args_text))
        return messages

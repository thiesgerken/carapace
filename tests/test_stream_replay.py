"""A client that connects while a model request streams gets what it missed, before any live message."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import patch

from carapace.server.websocket import WebSocketSubscriber
from carapace.session.live_stream import LiveStream
from carapace.session.types import ActiveSession
from carapace.ws_models import ToolCallDelta, ToolCallEnd, ToolCallStart, TurnMessage
from tests.session_helpers import _make_engine, _patch_sentinel


class _Socket:
    """Records what a WebSocket was sent; *on_send* runs inside every send, like a broadcast that interleaves."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.on_send: Any = None

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.append(data)
        if self.on_send is not None:
            hook, self.on_send = self.on_send, None
            await hook()


def _stream_messages(socket: _Socket) -> list[tuple[Any, ...]]:
    return [
        (m["type"], m.get("content") or m.get("args_delta") or m.get("tool"), m.get("replayed"))
        for m in socket.sent
        if m["type"] in {"token", "thinking", "tool_call_start", "tool_call_delta"}
    ]


async def _connect(active: ActiveSession, socket: _Socket) -> WebSocketSubscriber:
    """Subscribe like the chat WebSocket does, without the handshake's other messages."""
    subscriber = WebSocketSubscriber(socket)  # type: ignore[arg-type]
    active.subscribers.append(subscriber)
    await subscriber.finish_handshake(subscriber.begin_handshake(active))
    return subscriber


def test_a_client_that_connects_mid_stream_gets_the_unsaved_text_and_the_open_call(tmp_path: Path, db_factory) -> None:
    async def _run() -> None:
        engine = _make_engine(tmp_path, session_factory=db_factory)
        sid = engine.session_mgr.create_session("user", user="thies").session_id
        active = engine.get_or_activate(sid)
        mid_text, mid_call, after_narration = _Socket(), _Socket(), _Socket()

        async def _streaming_turn(*_args: Any, **callbacks: Any) -> tuple[list[Any], str, str, None]:
            await callbacks["on_token"]("Let me ")
            await callbacks["on_token"]("look")
            await _connect(active, mid_text)
            await callbacks["on_token"](" closer.")
            # The agent loop saves the narration when the tool call starts.
            await callbacks["on_tool_call_stream"](ToolCallStart(tool_call_id="call_1", tool="exec"))
            await callbacks["on_assistant_text"]("Let me look closer.")
            await callbacks["on_tool_call_stream"](ToolCallDelta(tool_call_id="call_1", args_delta='{"command": "ls'))
            await _connect(active, mid_call)
            await callbacks["on_tool_call_stream"](ToolCallDelta(tool_call_id="call_1", args_delta=' -la"}'))
            await callbacks["on_tool_call_stream"](ToolCallEnd(tool_call_id="call_1", aborted=False))
            await _connect(active, after_narration)
            await callbacks["on_token"]("Done.")
            return [], "Done.", "", None

        with patch("carapace.session.engine.run_agent_turn", new=_streaming_turn):
            await engine.send_message(sid, TurnMessage(content="hello"))
            assert active.agent_task is not None
            await active.agent_task

        assert _stream_messages(mid_text) == [
            ("token", "Let me look", True),
            ("token", " closer.", False),
            ("tool_call_start", "exec", None),
            ("tool_call_delta", '{"command": "ls', None),
            ("tool_call_delta", ' -la"}', None),
            ("token", "Done.", False),
        ]
        # The narration is an event by now, which the client loads with the history.
        assert _stream_messages(mid_call) == [
            ("tool_call_start", "exec", None),
            ("tool_call_delta", '{"command": "ls', None),
            ("tool_call_delta", ' -la"}', None),
            ("token", "Done.", False),
        ]
        assert _stream_messages(after_narration) == [("token", "Done.", False)]
        assert active.live_stream == LiveStream()

    with _patch_sentinel():
        asyncio.run(_run())


async def test_live_messages_during_the_handshake_follow_the_snapshot(tmp_path: Path, db_factory) -> None:
    with _patch_sentinel():
        engine = _make_engine(tmp_path, session_factory=db_factory)
    active = engine.get_or_activate(engine.session_mgr.create_session("user", user="thies").session_id)
    active.live_stream.add_text("abc")
    active.llm_request_thinking["req-1"] = "hm"
    active.live_stream.add_thinking("req-1")
    socket = _Socket()
    subscriber = WebSocketSubscriber(socket)  # type: ignore[arg-type]

    snapshot = subscriber.begin_handshake(active)
    await subscriber.on_token("d")
    assert socket.sent == []
    # A chunk that is broadcast while the snapshot is on its way out.
    socket.on_send = lambda: subscriber.on_token("e")
    await subscriber.finish_handshake(snapshot)
    await subscriber.on_token("f")

    assert _stream_messages(socket) == [
        ("token", "abc", True),
        ("thinking", "hm", True),
        ("token", "d", False),
        ("token", "e", False),
        ("token", "f", False),
    ]


def test_text_after_thinking_closes_the_thinking_bubble() -> None:
    stream = LiveStream()
    stream.add_thinking("req-1")
    stream.add_text("So")

    assert (stream.text, stream.open_thinking_request_id) == ("So", None)

import assert from "node:assert/strict";
import test from "node:test";

import { dropLiveText, streamText, streamThinking } from "./live-text";
import type { ChatMessage } from "./types";

const user: ChatMessage = { kind: "user", content: "hi" };

test("live text is appended to the open bubble; a bubble opens after anything else", () => {
  let messages = streamText([user], "Let me ", false);
  messages = streamText(messages, "look", false);
  assert.deepEqual(messages, [user, { kind: "streaming", content: "Let me look" }]);
});

test("replayed text replaces what the open bubble has, so a reconnect shows nothing twice", () => {
  const tail: ChatMessage[] = [user, { kind: "streaming", content: "me look" }];
  let messages = streamText(tail, "Let me look closer", true);
  assert.deepEqual(messages, [user, { kind: "streaming", content: "Let me look closer" }]);

  messages = streamText(messages, ".", false);
  assert.deepEqual(messages.at(-1), { kind: "streaming", content: "Let me look closer." });
});

test("replayed text opens the bubble of a client that had none", () => {
  assert.deepEqual(streamText([user], "Let me look", true), [user, { kind: "streaming", content: "Let me look" }]);
});

test("thinking streams the same way and keeps the bubble's reasoning figures", () => {
  const open: ChatMessage = { kind: "thinking_streaming", content: "the us", reasoningTokens: 12 };
  assert.deepEqual(streamThinking([user, open], "er", false), [user, { kind: "thinking_streaming", content: "the user", reasoningTokens: 12 }]);
  assert.deepEqual(streamThinking([user, open], "Hm, the user", true), [user, { kind: "thinking_streaming", content: "Hm, the user", reasoningTokens: 12 }]);
  assert.deepEqual(streamThinking([user], "Hm", true), [user, { kind: "thinking_streaming", content: "Hm" }]);
});

test("a reconnect drops the bubbles still being written and leaves the rest alone", () => {
  const settled: ChatMessage[] = [user, { kind: "assistant", content: "Done." }];
  assert.equal(dropLiveText(settled), settled);
  assert.deepEqual(dropLiveText([user, { kind: "thinking_streaming", content: "Hm" }, { kind: "streaming", content: "Let me" }]), [user]);
});

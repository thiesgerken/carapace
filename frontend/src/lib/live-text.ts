import type { ChatMessage } from "@/lib/types";

/**
 * The chat with a streamed piece of the answer in its open bubble, the last message if that is still
 * being written, or in a new one. A live piece is appended. A *replayed* one is everything the running
 * request wrote that no saved message holds, sent when the socket connects: it replaces what the bubble
 * has, so a reconnect shows nothing twice.
 */
export function streamText(messages: ChatMessage[], content: string, replayed: boolean): ChatMessage[] {
  const last = messages.at(-1);
  if (last?.kind !== "streaming") return [...messages, { kind: "streaming", content }];
  return messages.with(-1, { kind: "streaming", content: replayed ? content : last.content + content });
}

/** The same for streamed thinking and its open bubble. */
export function streamThinking(messages: ChatMessage[], content: string, replayed: boolean): ChatMessage[] {
  const last = messages.at(-1);
  if (last?.kind !== "thinking_streaming") return [...messages, { kind: "thinking_streaming", content }];
  return messages.with(-1, { ...last, content: replayed ? content : last.content + content });
}

/**
 * Without the bubbles still being written. For a socket that has just reconnected: the server sends what
 * the running request wrote and no saved message holds again, and what was saved meanwhile comes with the
 * history, so a bubble kept from before would show its text a second time.
 */
export function dropLiveText(messages: ChatMessage[]): ChatMessage[] {
  const isLiveText = (m: ChatMessage) => m.kind === "streaming" || m.kind === "thinking_streaming";
  return messages.some(isLiveText) ? messages.filter((m) => !isLiveText(m)) : messages;
}

import assert from "node:assert/strict";
import test from "node:test";
import { createTranslator } from "next-intl";
import { renderToStaticMarkup } from "react-dom/server";

import english from "../../messages/en.json";
import {
  SandboxHeaderStatus,
  appendEscalationCard,
  catchUpFromHistory,
  countSubmittedUserMessages,
  isTurnActionMessage,
  isUnattendedInputLocked,
  latestCompletedTurnStartMessageIndex,
  nextUnattendedInputLockBaseline,
  postAndReport,
  projectHistoryToMessages,
  sendAfterUnarchive,
} from "./chat-view";
import { turnTimelineHref } from "./message";
import { dropLiveText } from "@/lib/live-text";
import { startStreamedCall } from "@/lib/live-tool-calls";
import type { ChatMessage, HistoryMessage } from "@/lib/types";

test("countSubmittedUserMessages counts user messages, a slash line included, but no shorthand card", () => {
  assert.equal(
    countSubmittedUserMessages([
      { kind: "command", line: "/help", command: "help", data: { commands: [] } },
      { kind: "user", content: "/etc/hosts is broken" },
      { kind: "user", content: "build status" },
      { kind: "assistant", content: "ok" },
    ]),
    2,
  );
});

test("unattended toggle in an existing session waits for the next user message", () => {
  const baseline = nextUnattendedInputLockBaseline({
    previousSessionId: "session-1",
    sessionId: "session-1",
    previousUnattended: false,
    sessionUnattended: true,
    previousBaseline: null,
    submittedUserMessageCount: 2,
  });

  assert.equal(baseline, 2);
  assert.equal(isUnattendedInputLocked(true, 2, baseline), false);
  assert.equal(isUnattendedInputLocked(true, 3, baseline), true);
});

test("existing unattended sessions still lock after a submitted message already exists", () => {
  const baseline = nextUnattendedInputLockBaseline({
    previousSessionId: "session-1",
    sessionId: "session-2",
    previousUnattended: false,
    sessionUnattended: true,
    previousBaseline: null,
    submittedUserMessageCount: 4,
  });

  assert.equal(baseline, 0);
  assert.equal(isUnattendedInputLocked(true, 4, baseline), true);
});

test("user-approved tool call survives reload when the server rewrote the escalated event in place", () => {
  const args = { command: "git push" };
  const messages = projectHistoryToMessages([
    {
      role: "tool_call",
      content: "",
      tool: "exec",
      args,
      detail: "[user approved]",
      approval_source: "user",
      approval_verdict: "allow",
      tool_id: "tool-1",
    },
    { role: "approval_request", content: "", tool_call_id: "call-1", tool: "exec", args },
    { role: "approval_response", content: "", tool_call_id: "call-1", decision: "approved" },
    { role: "tool_result", content: "", tool: "exec", tool_id: "tool-1", result: "ok" },
  ]);

  assert.equal(messages.length, 1);
  const [toolCall] = messages;
  assert.equal(toolCall.kind, "tool_call");
  assert.equal(toolCall.approvalSource, "user");
  assert.equal(toolCall.approvalVerdict, "allow");
  assert.equal(toolCall.result, "ok");
});

test("a triggered turn keeps its trigger after reload; an older one without stays a plain user message", () => {
  const trigger = { automation_id: "digest", automation_name: "Daily digest", kind: "cron" as const, triggered_at: "2026-12-06T07:00:00Z" };
  const messages = projectHistoryToMessages([
    { role: "user", content: "digest prompt", event_index: 0, trigger },
    { role: "assistant", content: "Good morning.", event_index: 1 },
    { role: "user", content: "older digest prompt", event_index: 2 },
  ]);

  assert.deepEqual(
    messages.map((message) => (message.kind === "user" ? message.trigger ?? null : message.kind)),
    [trigger, "assistant", null],
  );
});

test("a move to the background survives a reload as its event line", () => {
  const messages = projectHistoryToMessages([
    { role: "user", content: "Sort my inbox", event_index: 0 },
    { role: "visibility", content: "", visibility: "background", actor: "user", reason: null, timestamp: "2026-12-06T07:00:00Z", event_index: 1 },
  ]);

  assert.deepEqual(messages.at(-1), {
    kind: "visibility",
    visibility: "background",
    actor: "user",
    reason: null,
    cause: undefined,
    timestamp: "2026-12-06T07:00:00Z",
  });
});

test("a failed turn's persisted error renders as a turn-terminal error after reload", () => {
  const messages = projectHistoryToMessages([
    { role: "user", content: "go on", event_index: 0 },
    { role: "error", content: "Session budget reached: cost $1.0525 / $1.0000.", event_index: 1 },
  ]);

  assert.equal(messages.length, 2);
  const [, error] = messages;
  assert.deepEqual(error, {
    kind: "error",
    detail: "Session budget reached: cost $1.0525 / $1.0000.",
    eventIndex: 1,
    compaction: undefined,
    turnTerminal: true,
    turnId: undefined,
    traceback: undefined,
  });
});

test("an unexpected error keeps its traceback after reload", () => {
  const [error] = projectHistoryToMessages([
    {
      role: "error",
      content: "The turn stopped on an unexpected error: InvalidURL: too long",
      traceback: "Traceback …",
      event_index: 0,
    },
  ]);
  assert.equal(error.kind === "error" && error.traceback, "Traceback …");
});

test("turn-ending errors carry turn actions, other errors do not", () => {
  assert.equal(isTurnActionMessage({ kind: "error", detail: "budget", eventIndex: 1, turnTerminal: true }), true);
  assert.equal(isTurnActionMessage({ kind: "error", detail: "Agent is busy" }), false);
});

test("a provider compaction event renders as a marker with the provider's summary or its failure", () => {
  const messages = projectHistoryToMessages([
    { role: "user", content: "go", event_index: 0 },
    { role: "compaction", content: "", provider: "anthropic", summary: "the user asked to go", event_index: 1 },
    { role: "compaction", content: "", provider: "openai", event_index: 2 },
    { role: "compaction", content: "", provider: "openai-codex", failed: "did not compact; compacting locally instead", event_index: 3 },
    { role: "compaction", content: "", provider: "openai-codex", failed: "rejected compaction: Unknown parameter", rejected: true, event_index: 4 },
  ]);

  assert.deepEqual(messages.slice(1), [
    { kind: "provider_compaction", provider: "anthropic", summary: "the user asked to go", failed: undefined, rejected: undefined },
    { kind: "provider_compaction", provider: "openai", summary: undefined, failed: undefined, rejected: undefined },
    { kind: "provider_compaction", provider: "openai-codex", summary: undefined, failed: "did not compact; compacting locally instead", rejected: undefined },
    { kind: "provider_compaction", provider: "openai-codex", summary: undefined, failed: "rejected compaction: Unknown parameter", rejected: true },
  ]);
});

test("appendEscalationCard skips a request that history already shows", () => {
  const request = {
    type: "approval_request" as const,
    tool_call_id: "call-1",
    tool: "exec",
    args: {},
    explanation: "",
  };
  const once = appendEscalationCard([], { kind: "approval", request });
  assert.equal(once.length, 1);
  assert.equal(appendEscalationCard(once, { kind: "approval", request }), once);
  assert.equal(
    appendEscalationCard(once, { kind: "approval", request: { ...request, tool_call_id: "call-2" } }).length,
    2,
  );
});

// Two runs stacked at the start, a message handed over between tool calls and a move inside the turn.
const stackedTurnHistory: HistoryMessage[] = [
  { role: "user", content: "first", event_index: 0, timestamp: "2026-12-06T09:00:00Z", turn_id: "t1" },
  { role: "assistant", content: "Done.", event_index: 1, timestamp: "2026-12-06T09:00:05Z", turn_id: "t1" },
  { role: "user", content: "mail one", event_index: 2, timestamp: "2026-12-06T10:00:00Z", turn_id: "t2", trigger: { automation_id: "mail", automation_name: "Mail router", kind: "api", triggered_at: "2026-12-06T10:00:00Z" } },
  { role: "user", content: "mail two", event_index: 3, timestamp: "2026-12-06T10:00:00Z", turn_id: "t2", trigger: { automation_id: "mail", automation_name: "Mail router", kind: "api", triggered_at: "2026-12-06T10:00:00Z" } },
  { role: "tool_call", content: "", tool: "exec", tool_id: "a", args: {}, event_index: 4 },
  { role: "tool_result", tool: "exec", tool_id: "a", content: "ok", event_index: 5 },
  { role: "visibility", content: "", visibility: "foreground", actor: "agent", reason: "needs a decision", event_index: 6 },
  { role: "user", content: "also check spam", event_index: 7, timestamp: "2026-12-06T10:00:20Z", turn_id: "t2" },
  { role: "tool_call", content: "", tool: "exec", tool_id: "b", args: {}, event_index: 8 },
  { role: "tool_result", tool: "exec", tool_id: "b", content: "ok", event_index: 9 },
  { role: "assistant", content: "Both filed.", event_index: 10, timestamp: "2026-12-06T10:00:30Z", turn_id: "t2" },
];

test("the user messages of one turn share it: one turn index, one duration from the first, one tool count", () => {
  const messages = projectHistoryToMessages(stackedTurnHistory);
  assert.deepEqual(
    messages.flatMap((message) => (message.kind === "user" ? [[message.content, message.turnIndex, message.trigger?.automation_name ?? null]] : [])),
    [["first", 1, null], ["mail one", 2, "Mail router"], ["mail two", 2, "Mail router"], ["also check spam", 2, null]],
  );
  const answer = messages.at(-1);
  assert.equal(answer?.kind, "assistant");
  assert.deepEqual(answer?.kind === "assistant" ? [answer.turnIndex, answer.turnDurationMs, answer.toolCount] : null, [2, 30_000, 2]);
});

test("a turn that crashed without an answer or error ends where a user message with another turn id starts", () => {
  const history: HistoryMessage[] = [
    { role: "user", content: "go", event_index: 0, turn_id: "t1" },
    { role: "user", content: "hello?", event_index: 1, turn_id: "t2" },
    { role: "assistant", content: "Here.", event_index: 2, turn_id: "t2" },
  ];
  const messages = projectHistoryToMessages(history);
  assert.deepEqual(messages.flatMap((message) => (message.kind === "user" ? [message.turnIndex] : [])), [1, 2]);
  assert.equal(latestCompletedTurnStartMessageIndex(messages), 1);
});

test("user messages from before turn ids each start a turn", () => {
  const messages = projectHistoryToMessages([
    { role: "user", content: "go", event_index: 0 },
    { role: "user", content: "go again", event_index: 1 },
  ]);
  assert.deepEqual(messages.flatMap((message) => (message.kind === "user" ? [message.turnIndex] : [])), [1, 2]);
});

test("Retry starts from the latest turn's first user message", () => {
  const messages = projectHistoryToMessages(stackedTurnHistory);
  const start = latestCompletedTurnStartMessageIndex(messages);
  assert.equal(messages[start].kind === "user" ? messages[start].content : null, "mail one");
});

test("Retry on a one-message turn starts from its only user message, as before", () => {
  const messages = projectHistoryToMessages([
    { role: "user", content: "one", event_index: 0 },
    { role: "assistant", content: "1", event_index: 1 },
    { role: "user", content: "two", event_index: 2 },
    { role: "assistant", content: "2", event_index: 3 },
  ]);
  assert.equal(latestCompletedTurnStartMessageIndex(messages), 2);
  assert.equal(latestCompletedTurnStartMessageIndex(messages.slice(0, 3)), 0);
  assert.equal(latestCompletedTurnStartMessageIndex(messages.slice(0, 1)), 1);
});

test("the compaction rail counts the turns it folds, not their user messages", () => {
  const folded = { folded_into: "n1" };
  const [rail] = projectHistoryToMessages([
    { role: "user", content: "mail one", event_index: 0, turn_id: "t1", compaction: folded },
    { role: "user", content: "mail two", event_index: 1, turn_id: "t1", compaction: folded },
    { role: "assistant", content: "Filed.", event_index: 2, turn_id: "t1", compaction: folded },
    { role: "user", content: "thanks", event_index: 3, turn_id: "t2", compaction: folded },
    { role: "assistant", content: "Sure.", event_index: 4, turn_id: "t2", compaction: folded },
  ]);
  assert.equal(rail.kind === "compaction_summary" ? rail.turnCount : null, 2);
});

test("a failed turn's error carries its turn id, like a successful turn's last bubble", () => {
  const [, error] = projectHistoryToMessages([
    { role: "user", content: "go on", event_index: 0, turn_id: "9c1e0a7f" },
    { role: "error", content: "The previous turn was interrupted before completion.", event_index: 1, turn_id: "9c1e0a7f" },
  ]);
  assert.equal(error.kind === "error" ? error.turnId : null, "9c1e0a7f");
});

test("only the bubble that ended a turn carries its turn id", () => {
  const messages = projectHistoryToMessages([
    { role: "user", content: "check the backups", event_index: 0, turn_id: "9c1e0a7f" },
    { role: "assistant", content: "Looking.", event_index: 1, partial: true },
    { role: "assistant", content: "All fine.", event_index: 2, turn_id: "9c1e0a7f" },
  ]);
  assert.deepEqual(messages.map((message) => (message.kind === "assistant" ? message.turnId : null)), [null, undefined, "9c1e0a7f"]);
});

test("the debug link opens the timeline tab on the turn", () => {
  assert.equal(turnTimelineHref("s 1", "9c1e0a7f"), "/?session=s%201&view=debug&tab=timeline&turn=9c1e0a7f");
});

test("the header's sandbox status shows liveness with details as tooltip, and nothing without a sandbox", () => {
  const t = createTranslator({ locale: "en", messages: english, namespace: "chatView" }) as never;
  const running = renderToStaticMarkup(
    <SandboxHeaderStatus
      sandbox={{ exists: true, status: "running", storage_present: true, sandbox_id: "sbx-1", last_measured_used_bytes: 5 * 1024 * 1024 }}
      t={t}
    />,
  );
  assert.match(running, /title="Running\n5\.0 MB used\nSandbox ID: sbx-1"/);
  assert.match(running, /bg-success/);
  assert.match(running, />Running<\/span>$/);

  assert.equal(renderToStaticMarkup(<SandboxHeaderStatus sandbox={{ exists: false, status: "missing", storage_present: false }} t={t} />), "");
  assert.equal(renderToStaticMarkup(<SandboxHeaderStatus sandbox={null} t={t} />), "");
});

test("after a reconnect the chat catches up from the history on a result the socket missed", () => {
  // The disconnect stopped the spinner; the result was broadcast while the socket was down.
  const live: ChatMessage[] = [
    { kind: "user", content: "read the weather skill" },
    { kind: "tool_call", tool: "read_skill", args: { skill_name: "weather" }, detail: "", loading: false, toolId: "tool-1" },
  ];
  const history: HistoryMessage[] = [
    { role: "user", content: "read the weather skill" },
    { role: "tool_call", content: "", tool: "read_skill", args: { skill_name: "weather" }, detail: "", tool_id: "tool-1", model_tool_call_id: "call_1" },
    { role: "tool_result", content: "", tool: "read_skill", tool_id: "tool-1", result: "# weather\n\nThe commands are on PATH." },
    { role: "tool_call", content: "", tool: "exec", args: { command: "weather" }, detail: "", tool_id: "tool-2", model_tool_call_id: "call_2" },
  ];
  const span = {
    type: "span", turn_id: "t1", span_id: "s1", kind: "sandbox", name: "ensure", status: "running",
    started_at: "2026-11-27T12:00:00Z", tool_call_id: "call_2", replayed: true,
  } as const;

  const [, skill, exec] = catchUpFromHistory(live, history, [span]);
  assert.equal(skill.kind === "tool_call" && skill.result, "# weather\n\nThe commands are on PATH.");
  assert.equal(skill.kind === "tool_call" && skill.loading, false);
  // The call that still runs spins again with its replayed step.
  assert.equal(exec.kind === "tool_call" && exec.loading, true);
  assert.equal(exec.kind === "tool_call" && exec.runningSpans?.[0]?.name, "ensure");
});

test("a reconnect in the middle of a reply keeps what the model has written so far at the end", () => {
  // The history gets narration only once a model response finishes, so it lacks the text in flight.
  const history: HistoryMessage[] = [
    { role: "user", content: "summarize the skill" },
    { role: "tool_call", content: "", tool: "read_skill", args: { skill_name: "weather" }, detail: "", tool_id: "tool-1" },
    { role: "tool_result", content: "", tool: "read_skill", tool_id: "tool-1", result: "# weather" },
  ];
  const live: ChatMessage[] = [
    { kind: "user", content: "summarize the skill" },
    { kind: "tool_call", tool: "read_skill", args: { skill_name: "weather" }, detail: "", loading: false, toolId: "tool-1" },
    { kind: "thinking_streaming", content: "The skill has one command" },
    { kind: "streaming", content: "The weather skill gives you" },
  ];

  const caughtUp = catchUpFromHistory(live, history, []);
  assert.deepEqual(caughtUp.map((m) => m.kind), ["user", "tool_call", "thinking_streaming", "streaming"]);
  assert.equal(caughtUp[1].kind === "tool_call" && caughtUp[1].result, "# weather");
  // Last, so the next token appends to it rather than starting a new reply with only the tail.
  assert.deepEqual(caughtUp.at(-1), { kind: "streaming", content: "The weather skill gives you" });
});

test("narration saved while the socket was down shows once after the reconnect", () => {
  const live: ChatMessage[] = [
    { kind: "user", content: "summarize the skill" },
    { kind: "streaming", content: "Let me read" },
  ];
  // The model finished the sentence and started a tool call while the socket was down: the server
  // has nothing unsaved to replay.
  const history: HistoryMessage[] = [
    { role: "user", content: "summarize the skill" },
    { role: "assistant", content: "Let me read the skill first.", partial: true },
    { role: "tool_call", content: "", tool: "read_skill", args: { skill_name: "weather" }, detail: "", tool_id: "tool-1" },
  ];

  const caughtUp = catchUpFromHistory(dropLiveText(live), history, []);
  assert.deepEqual(caughtUp.map((m) => m.kind), ["user", "assistant", "tool_call"]);
  assert.equal(caughtUp[1].kind === "assistant" && caughtUp[1].content, "Let me read the skill first.");
});

test("the first history load keeps what the socket replayed before it arrived", () => {
  // The socket connected and replayed the running request before the history response came back.
  const live: ChatMessage[] = startStreamedCall([{ kind: "streaming", content: "Let me read the skill" }], "call_2", "exec");
  const history: HistoryMessage[] = [
    { role: "user", content: "summarize the skill" },
    { role: "tool_call", content: "", tool: "read_skill", args: { skill_name: "weather" }, detail: "", tool_id: "tool-1" },
    { role: "tool_result", content: "", tool: "read_skill", tool_id: "tool-1", result: "# weather" },
  ];

  const loaded = catchUpFromHistory(live, history, []);
  assert.deepEqual(loaded.map((m) => m.kind), ["user", "tool_call", "streaming", "tool_call"]);
  assert.deepEqual(loaded.slice(2), live);
});

test("a send into an archived session unarchives it before the message goes out", async () => {
  const calls: string[] = [];
  const wentOut = await sendAfterUnarchive(
    async () => {
      await Promise.resolve();
      calls.push("unarchive");
    },
    async () => {
      calls.push("send");
      return true;
    },
    () => calls.push("error"),
  );
  assert.equal(wentOut, true);
  assert.deepEqual(calls, ["unarchive", "send"]);
});

test("a failed unarchive shows why and sends nothing", async () => {
  const calls: unknown[] = [];
  const failure = new Error("Failed to update the session");
  const wentOut = await sendAfterUnarchive(
    async () => {
      throw failure;
    },
    async () => {
      calls.push("send");
      return true;
    },
    (error) => calls.push(error),
  );
  assert.equal(wentOut, false);
  assert.deepEqual(calls, [failure]);
});

test("a send that fails during a turn only shows why: the turn goes on", async () => {
  const calls: string[] = [];
  const wentOut = await postAndReport(async () => { throw new Error("502"); }, true, {
    showError: () => calls.push("show error"),
    undoStart: () => calls.push("undo start"),
  });
  assert.equal(wentOut, false);
  assert.deepEqual(calls, ["show error"]);
});

test("a send that fails at an idle session takes back the turn it started", async () => {
  const calls: string[] = [];
  const wentOut = await postAndReport(async () => { throw new Error("502"); }, false, {
    showError: () => calls.push("show error"),
    undoStart: () => calls.push("undo start"),
  });
  assert.equal(wentOut, false);
  assert.deepEqual(calls, ["undo start"]);
});

test("a send that goes out reports it", async () => {
  const wentOut = await postAndReport(async () => {}, true, {
    showError: () => assert.fail("no error"),
    undoStart: () => assert.fail("no error"),
  });
  assert.equal(wentOut, true);
});

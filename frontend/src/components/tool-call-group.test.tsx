import assert from "node:assert/strict";
import test from "node:test";

import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { click, installDom, renderReact } from "../../test/react-test-utils";
import type { ChatMessage } from "@/lib/types";
import { ToolCallGroup, groupRenderItems } from "./tool-call-group";

function tool(tool: string, path: string): ChatMessage {
  return { kind: "tool_call", tool, args: { path }, detail: "" };
}

function headerLabel(container: Element): string {
  const button = container.querySelector("button")?.cloneNode(true) as HTMLButtonElement;
  button.querySelectorAll('[aria-hidden="true"]').forEach((node) => node.remove());
  return button.textContent ?? "";
}

test("sent files and artifact references split completed and active tool groups rather than disappearing inside them", () => {
  const messages: ChatMessage[] = [
    { kind: "thinking", content: "Preparing files" },
    tool("write", "/workspace/artifacts/report/index.html"),
    { kind: "tool_call", tool: "show_artifact", args: { slug: "report" }, detail: "" },
    tool("send_file", "/workspace/chart.png"),
    tool("send_file", "/workspace/data.csv"),
    tool("exec", "/workspace"),
    { kind: "thinking_streaming", content: "Checking results" },
  ];
  assert.deepEqual(groupRenderItems(messages), [
    { type: "group", start: 0, indices: [0, 1], inProgress: false },
    { type: "message", index: 2 },
    { type: "message", index: 3 },
    { type: "message", index: 4 },
    { type: "group", start: 5, indices: [5, 6], inProgress: true },
  ]);
});

test("a group's summary counts calls that never ran apart from the ones that did", async () => {
  const restore = installDom();
  try {
    const items: ChatMessage[] = [tool("exec", "/workspace"), { kind: "tool_call", tool: "exec", args: {}, detail: "", notRun: true }, tool("write", "/workspace/a.md")];
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages}>
        <ToolCallGroup items={items} inProgress={false}>{null}</ToolCallGroup>
      </NextIntlClientProvider>,
    );
    assert.equal(view.container.textContent, "Ran 1 command, wrote 1 file, 1 not run");
    await view.unmount();
  } finally {
    restore();
  }
});

test("a collapsed group names the step its running call waits for", async () => {
  const restore = installDom();
  try {
    const items: ChatMessage[] = [
      { kind: "thinking", content: "Needs a skill" },
      {
        kind: "tool_call", tool: "read_skill", args: { skill_name: "ferret" }, detail: "", loading: true, toolCallId: "call_1",
        runningSpans: [{ spanId: "b", kind: "skill", name: "build wait", startedAt: 0 }],
      },
    ];
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <ToolCallGroup items={items} inProgress>{null}</ToolCallGroup>
      </NextIntlClientProvider>,
    );
    const header = () => headerLabel(view.container);
    assert.equal(header(), "Reading 1 skill", "the open group shows the step on the card itself");
    await click(view.container.querySelector("button")!);
    assert.equal(header(), "Reading 1 skill · Waiting for the skill build…");
    await view.unmount();
  } finally {
    restore();
  }
});

test("the group shows a review only when collapsed and never animates an approval wait", async () => {
  const restore = installDom();
  try {
    const running = { kind: "tool_call", tool: "exec", args: { command: "printf demo" }, detail: "", loading: true } as const;
    const span = { spanId: "review", kind: "sentinel", name: "tool_call", startedAt: 0 };
    const reviewing = { ...running, runningSpans: [span] };
    const done = { ...running, loading: false, result: "demo" };
    const card = (items: ChatMessage[]) => (
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <ToolCallGroup items={items} inProgress>{null}</ToolCallGroup>
      </NextIntlClientProvider>
    );
    const view = await renderReact(card([reviewing, done]));
    const sweep = () => view.container.querySelector<HTMLElement>("button [data-tool-activity]");
    assert.equal(sweep(), null, "a group with only a reviewing tool rests while open");
    await click(view.container.querySelector("button")!);
    assert.equal(headerLabel(view.container), "Checking · Running 2 commands");
    assert.equal(sweep()?.textContent, "Checking", "the collapsed warm sweep is on Checking, not the command summary");
    await click(view.container.querySelector("button")!);
    await view.rerender(card([reviewing, running]));
    assert.equal(sweep()?.dataset.toolActivity, "running", "a parallel dispatch still has its ordinary running summary");
    await click(view.container.querySelector("button")!);
    await view.rerender(card([reviewing, { ...running, runningSpans: [{ ...span, kind: "wait", name: "approval" }] }]));
    assert.match(headerLabel(view.container), /Waiting for approval…/);
    assert.equal(sweep(), null);
    await view.rerender(card([{ ...running, argsText: "{}" }, done]));
    assert.equal(headerLabel(view.container), "Preparing tool calls");
    await view.unmount();
  } finally {
    restore();
  }
});

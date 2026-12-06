import assert from "node:assert/strict";
import test from "node:test";
import { Archive } from "lucide-react";
import { NextIntlClientProvider } from "next-intl";
import type { ComponentProps } from "react";

import messages from "../../messages/en.json";
import { click, installDom, renderReact, runInAct } from "../../test/react-test-utils";
import { getChatDraft, saveChatDraft } from "@/lib/storage";
import type { BudgetGauge, QueuedMessage, RecalledMessage, TurnUsage } from "@/lib/types";

import { ChatInput, visibleBudgetGauges } from "./chat-input";

function autonomy(streak: number, limit: number): BudgetGauge {
  return {
    key: "autonomy",
    label: "Autonomy",
    current_value: String(streak),
    current_amount: streak,
    limit_value: String(limit),
    fill_pct: (100 * streak) / limit,
    reached: streak >= limit,
  };
}

function usage(budgetGauges: BudgetGauge[]): TurnUsage {
  return { input_tokens: 0, output_tokens: 0, budget_gauges: budgetGauges };
}

test("the autonomy bar shows only above half of the limit", () => {
  assert.deepEqual(visibleBudgetGauges(usage([autonomy(1, 10)])), []);
  assert.deepEqual(visibleBudgetGauges(usage([autonomy(5, 10)])), []);
  assert.deepEqual(visibleBudgetGauges(usage([autonomy(6, 10)])).map((gauge) => gauge.key), ["autonomy"]);
});

test("other gauges still show as soon as they have spend", () => {
  const toolCalls: BudgetGauge = { ...autonomy(1, 10), key: "tool_calls", label: "Tool calls" };
  assert.deepEqual(visibleBudgetGauges(usage([toolCalls, autonomy(1, 10)])).map((gauge) => gauge.key), ["tool_calls"]);
});

/** Renders a composer holding *draft*, as if typed before. */
async function renderComposer(draft: string, props: Partial<ComponentProps<typeof ChatInput>>) {
  const restore = installDom();
  // The composer asks for the pointer type; jsdom has no matchMedia.
  window.matchMedia = ((query: string) => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
  saveChatDraft("s1", draft);
  const view = await renderReact(
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      <ChatInput sessionId="s1" onSend={() => {}} connected agentName="carapace" {...props} />
    </NextIntlClientProvider>,
  );
  const textarea = view.container.querySelector("textarea") as HTMLTextAreaElement;
  const sendButton = view.container.querySelector(`button[title="${messages.chatInput.sendMessageTooltip}"]`) as HTMLButtonElement;
  return {
    view,
    textarea,
    sendButton,
    async cleanup() {
      await view.unmount();
      restore();
    },
  };
}

test("a notice shows above an enabled input", async () => {
  const composer = await renderComposer("", { notice: { icon: Archive, message: "This session is archived." } });
  try {
    assert.match(composer.view.container.textContent ?? "", /This session is archived\./);
    assert.equal(composer.textarea.disabled, false);
  } finally {
    await composer.cleanup();
  }
});

test("a send that waits keeps the message with a spinner, and clears it once it went out", async () => {
  let wentOut: (value: boolean) => void = () => {};
  const sends: string[] = [];
  const composer = await renderComposer("hello", {
    onSend: (content) => {
      sends.push(content);
      return new Promise<boolean>((resolve) => { wentOut = resolve; });
    },
  });
  try {
    await click(composer.sendButton);
    assert.deepEqual(sends, ["hello"]);
    assert.equal(composer.textarea.value, "hello");
    assert.equal(composer.textarea.readOnly, true);
    assert.ok(composer.sendButton.querySelector(".animate-spin"));

    await click(composer.sendButton);
    assert.deepEqual(sends, ["hello"], "a second click while waiting sends nothing");

    await runInAct(async () => {
      wentOut(true);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.equal(composer.textarea.value, "");
    assert.equal(getChatDraft("s1"), "");
  } finally {
    await composer.cleanup();
  }
});

test("a send that did not go out leaves the message for another try", async () => {
  const composer = await renderComposer("hello", { onSend: async () => false });
  try {
    await click(composer.sendButton);
    assert.equal(composer.textarea.value, "hello");
    assert.equal(composer.textarea.readOnly, false);
    assert.equal(getChatDraft("s1"), "hello");
    assert.equal(composer.sendButton.querySelector(".animate-spin"), null);
  } finally {
    await composer.cleanup();
  }
});

const queued: QueuedMessage[] = [
  { id: "q1", content: "also check spam", attachments: [], trigger: null, send_now: false, created_at: "2026-12-06T10:00:00Z" },
  {
    id: "q2",
    content: "",
    attachments: [{ name: "invoice.pdf", path: "/tmp/uploads/invoice.pdf", file_id: "f1", size: 1200, mime: "application/pdf" }],
    trigger: null,
    send_now: false,
    created_at: "2026-12-06T10:00:05Z",
  },
];

/** A composer with the queue above it, whose recall answers *recalled* and records the ids it was asked for. */
async function renderQueue(draft: string, recalled: RecalledMessage | null) {
  const recalls: string[] = [];
  const composer = await renderComposer(draft, {
    queue: queued,
    onRecall: async (id) => {
      recalls.push(id);
      return recalled;
    },
  });
  // jsdom has no <dialog> modality.
  window.HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  const recallButtons = [...composer.view.container.querySelectorAll(`button[aria-label="${messages.chatInput.queue.recall}"]`)];
  const dialogButton = (label: string) =>
    [...composer.view.container.querySelectorAll("dialog button")].find((button) => button.textContent === label) as HTMLButtonElement;
  return { ...composer, recalls, recallButtons, dialogButton };
}

const settle = () => runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));

test("the queue shows above the composer: a row per message with its preview and attachment chips", async () => {
  const composer = await renderQueue("", null);
  try {
    const rows = [...composer.view.container.querySelectorAll("section li")].map((row) => row.textContent);
    assert.deepEqual(rows, ["also check spam", "invoice.pdf"]);
    assert.match(composer.view.container.textContent ?? "", /2 messages wait for the agent/);
    assert.equal(composer.recallButtons.length, 2);
  } finally {
    await composer.cleanup();
  }
});

test("recall into an empty composer fills it with the message's text and attachments, without asking", async () => {
  const composer = await renderQueue("", { content: "also check spam", attachments: queued[1].attachments, trigger: null });
  try {
    await click(composer.recallButtons[0]);
    await settle();
    assert.deepEqual(composer.recalls, ["q1"]);
    assert.equal(composer.view.container.querySelector("dialog"), null);
    assert.equal(composer.textarea.value, "also check spam");
    const chips = [...composer.view.container.querySelectorAll(`button[title="${messages.chatInput.removeAttachment}"]`)];
    assert.deepEqual(chips.map((remove) => remove.parentElement?.textContent), ["invoice.pdf1.2 KB"]);
  } finally {
    await composer.cleanup();
  }
});

test("recall into a composer with a draft asks first, with Append focused, and Append keeps the draft", async () => {
  const composer = await renderQueue("my draft", { content: "also check spam", attachments: [], trigger: null });
  try {
    await click(composer.recallButtons[0]);
    assert.deepEqual(composer.recalls, [], "nothing leaves the queue before the choice");
    const append = composer.dialogButton(messages.chatInput.queue.recallDialog.append);
    assert.ok(document.activeElement === append, "Append has the focus");
    await click(append);
    await settle();
    assert.deepEqual(composer.recalls, ["q1"]);
    assert.equal(composer.textarea.value, "my draft\n\nalso check spam");
    assert.equal(composer.view.container.querySelector("dialog"), null);
  } finally {
    await composer.cleanup();
  }
});

test("Replace puts the recalled message in place of the draft", async () => {
  const composer = await renderQueue("my draft", { content: "also check spam", attachments: [], trigger: null });
  try {
    await click(composer.recallButtons[0]);
    await click(composer.dialogButton(messages.chatInput.queue.recallDialog.replace));
    await settle();
    assert.equal(composer.textarea.value, "also check spam");
  } finally {
    await composer.cleanup();
  }
});

test("Cancel leaves the draft and the queue alone", async () => {
  const composer = await renderQueue("my draft", { content: "also check spam", attachments: [], trigger: null });
  try {
    await click(composer.recallButtons[0]);
    await click(composer.dialogButton(messages.chatInput.queue.recallDialog.cancel));
    await settle();
    assert.deepEqual(composer.recalls, []);
    assert.equal(composer.textarea.value, "my draft");
    assert.equal(composer.view.container.querySelector("dialog"), null);
  } finally {
    await composer.cleanup();
  }
});

test("a recall that comes too late leaves the composer alone", async () => {
  const composer = await renderQueue("my draft", null);
  try {
    await click(composer.recallButtons[0]);
    await click(composer.dialogButton(messages.chatInput.queue.recallDialog.append));
    await settle();
    assert.deepEqual(composer.recalls, ["q1"]);
    assert.equal(composer.textarea.value, "my draft");
  } finally {
    await composer.cleanup();
  }
});

test("without a recall action (an archived session) the queue's recall buttons are off", async () => {
  const composer = await renderComposer("", { queue: queued });
  try {
    const buttons = [...composer.view.container.querySelectorAll(`button[aria-label="${messages.chatInput.queue.recall}"]`)] as HTMLButtonElement[];
    assert.deepEqual(buttons.map((button) => button.disabled), [true, true]);
  } finally {
    await composer.cleanup();
  }
});

test("send now on a queued row hands its id over; a marked row shows it on its way instead", async () => {
  const sent: string[] = [];
  const composer = await renderComposer("", {
    queue: [queued[0], { ...queued[1], send_now: true }],
    onRecall: async () => null,
    onSendNow: (id) => sent.push(id),
  });
  try {
    const sendNow = [
      ...composer.view.container.querySelectorAll(`button[aria-label="${messages.chatInput.queue.sendNow}"]`),
    ] as HTMLButtonElement[];
    assert.equal(sendNow.length, 1);
    await click(sendNow[0]);
    assert.deepEqual(sent, ["q1"]);
    const rows = [...composer.view.container.querySelectorAll("section li")].map((row) => row.textContent);
    assert.deepEqual(rows, ["also check spam", `invoice.pdf${messages.chatInput.queue.sendNowPending}`]);
  } finally {
    await composer.cleanup();
  }
});

test("without send now the queue rows offer only recall", async () => {
  const composer = await renderQueue("", null);
  try {
    const sendNow = composer.view.container.querySelectorAll(`button[aria-label="${messages.chatInput.queue.sendNow}"]`);
    assert.equal(sendNow.length, 0);
  } finally {
    await composer.cleanup();
  }
});

test("an interrupt that did not go out leaves the message in the composer", async () => {
  const composer = await renderComposer("stop, do this", { waiting: true, onInterrupt: async () => false });
  try {
    await runInAct(() => {
      composer.textarea.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", altKey: true, bubbles: true }));
    });
    await settle();
    assert.equal(composer.textarea.value, "stop, do this");
  } finally {
    await composer.cleanup();
  }
});

test("a recall appends to what was typed while it was on its way", async () => {
  let answer: (recalled: RecalledMessage | null) => void = () => {};
  const composer = await renderComposer("", {
    queue: queued,
    onRecall: () => new Promise((resolve) => { answer = resolve; }),
  });
  try {
    const [recall] = composer.view.container.querySelectorAll(`button[aria-label="${messages.chatInput.queue.recall}"]`);
    await click(recall);
    await runInAct(() => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")?.set?.call(composer.textarea, "typed meanwhile");
      composer.textarea.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    await runInAct(async () => {
      answer({ content: "also check spam", attachments: [], trigger: null });
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.equal(composer.textarea.value, "typed meanwhile\n\nalso check spam");
  } finally {
    await composer.cleanup();
  }
});

test("a queued run shows whose it is", async () => {
  const run: QueuedMessage = {
    ...queued[0],
    id: "q3",
    content: "This is an invocation of automation `mail`.",
    trigger: { automation_id: "mail", automation_name: "Mail router", kind: "api", triggered_at: "2026-12-06T10:01:00Z" },
  };
  const composer = await renderComposer("", { queue: [queued[0], run] });
  try {
    const rows = [...composer.view.container.querySelectorAll("section li")];
    assert.equal(rows[0].querySelector(`[title^="Queued run"]`), null);
    assert.equal(rows[1].querySelector(`[title="Queued run of Mail router"]`)?.textContent, "Mail router");
  } finally {
    await composer.cleanup();
  }
});

test("a queued run offers send now like the user's own messages", async () => {
  const run: QueuedMessage = {
    ...queued[0],
    id: "r1",
    content: "New mail from the plumber.",
    trigger: { automation_id: "mail", automation_name: "Mail router", kind: "api", triggered_at: "2026-12-06T10:00:00Z" },
  };
  const sent: string[] = [];
  const composer = await renderComposer("", { queue: [run], onRecall: async () => null, onSendNow: (id) => sent.push(id) });
  try {
    const [sendNow] = composer.view.container.querySelectorAll(`button[aria-label="${messages.chatInput.queue.sendNow}"]`);
    await click(sendNow as HTMLButtonElement);
    assert.deepEqual(sent, ["r1"]);
  } finally {
    await composer.cleanup();
  }
});

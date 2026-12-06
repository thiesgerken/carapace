import assert from "node:assert/strict";
import test from "node:test";
import { Archive } from "lucide-react";
import { NextIntlClientProvider } from "next-intl";
import type { ComponentProps } from "react";

import messages from "../../messages/en.json";
import { click, installDom, renderReact, runInAct } from "../../test/react-test-utils";
import { getChatDraft, saveChatDraft } from "@/lib/storage";
import type { BudgetGauge, TurnUsage } from "@/lib/types";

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

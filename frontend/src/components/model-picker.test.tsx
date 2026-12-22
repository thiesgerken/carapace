import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";
import { useEffect, useState } from "react";

import messages from "../../messages/en.json";
import { click, installDom, renderReact, runInAct } from "../../test/react-test-utils";
import type { AvailableModelInfo } from "@/lib/api";
import type { SessionInfo } from "@/lib/types";

import { ChatInput } from "./chat-input";
import { ChatGptConnectionProvider, useLockedRoles } from "./chatgpt-connection";
import { LockedModelNotice } from "./locked-model-notice";
import { ModelPicker } from "./model-picker";

const SERVER = "https://carapace.example.test";
const CODEX = { id: "openai-codex:gpt-5.5", provider: "openai-codex", name: "gpt-5.5" };
/** An ID says nothing about the provider. */
const CUSTOM_CODEX = "proxy:gpt-5.5";
/** Needs a subscription as well, but is no longer offered to anyone. */
const GONE_CODEX = "codex-legacy";
const SONNET = { id: "anthropic:claude-sonnet-4-6", provider: "anthropic", name: "claude-sonnet-4-6" };

const settle = () => runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));

/** Renders *node* for a user whose subscription status is `connection.connected`; null fails to load it. */
async function renderFor(connection: { connected: boolean | null }, node: React.ReactNode, platformModels = { agent: SONNET.id, sentinel: SONNET.id }) {
  const restore = installDom();
  // The composer asks for the pointer type; jsdom has no matchMedia.
  window.matchMedia = ((query: string) => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const { pathname } = new URL(String(input));
    if (pathname === "/api/user/codex") {
      return connection.connected === null
        ? Response.json({ detail: "boom" }, { status: 500 })
        : Response.json({ connected: connection.connected, email: null, updated_at: null, models: [CODEX.id, CUSTOM_CODEX, GONE_CODEX] });
    }
    assert.equal(pathname, "/api/user/settings");
    return Response.json({
      server_defaults: { models: platformModels, budget: {}, memory_prompt_budget_tokens: 4000 },
      available_models: [CODEX, SONNET],
      settings: { timezone: "UTC", default_models: { sentinel: SONNET.id }, memory: { auto_mode: false, budget: {}, prompt_budget_tokens: null } },
    });
  }) as typeof fetch;
  const view = await renderReact(
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      <ChatGptConnectionProvider server={SERVER} token="">{node}</ChatGptConnectionProvider>
    </NextIntlClientProvider>,
  );
  await settle();
  await settle();
  return {
    container: view.container,
    option: (id: string) => Array.from(view.container.querySelectorAll("[role=option]")).find((option) => option.textContent?.includes(id)),
    async cleanup() {
      await view.unmount();
      globalThis.fetch = originalFetch;
      restore();
    },
  };
}

function picker(onChange: (value: string | null) => void, forAllUsers = false) {
  return <ModelPicker value={null} entries={[CODEX, SONNET]} onChange={onChange} disabled={false} defaultLabel="Default" forAllUsers={forAllUsers} />;
}

test("a subscription model is locked with a reason until the user connects", async () => {
  const chosen: (string | null)[] = [];
  const connection = { connected: false };
  const page = await renderFor(connection, picker((value) => chosen.push(value)));
  try {
    await click(page.container.querySelector("button")!);
    const locked = page.option(CODEX.id)!;
    assert.equal(locked.getAttribute("aria-disabled"), "true");
    assert.equal(document.getElementById(locked.getAttribute("aria-describedby")!)?.textContent, messages.modelPicker.subscriptionHint);
    assert.equal(page.container.querySelector("a")?.getAttribute("href"), "/settings/account#chatgpt");
    assert.equal(page.option(SONNET.id)?.hasAttribute("aria-disabled"), false);
    await click(locked);
    assert.deepEqual(chosen, []);

    connection.connected = true;
    await runInAct(() => { window.dispatchEvent(new window.Event("focus")); });
    await settle();
    await settle();
    // Not compared to null: on failure, assert would inspect the element and with it the whole React tree.
    assert.equal(page.container.querySelectorAll("a").length, 0);
    await click(page.option(CODEX.id)!);
    assert.deepEqual(chosen, [CODEX.id]);
  } finally {
    await page.cleanup();
  }
});

test("nothing is locked in platform-wide pickers or while the status is unknown", async () => {
  for (const [connected, forAllUsers] of [[false, true], [null, false]] as const) {
    const page = await renderFor({ connected }, picker(() => undefined, forAllUsers));
    try {
      await click(page.container.querySelector("button")!);
      assert.equal(page.option(CODEX.id)?.hasAttribute("aria-disabled"), false);
    } finally {
      await page.cleanup();
    }
  }
});

test("prices are told apart as reported, estimated and unknown, and the list explains them once", async () => {
  const cheap = { input: "0.0750000", output: "0.3000000" };
  const reported = { ...SONNET, price: { input: "2.0000000", output: "10.0000000" } };
  const estimated = { id: "proxy:estimated", provider: "openai-chat", name: "estimated", estimated_price: cheap };
  const unknown = { id: "proxy:unknown", provider: "openai-chat", name: "unknown" };
  const subscription = { ...CODEX, estimated_price: cheap };
  const render = (entries: AvailableModelInfo[]) => renderFor({ connected: true }, (
    <ModelPicker value={reported.id} entries={entries} onChange={() => undefined} disabled={false} defaultLabel="Default" />
  ));
  const page = await render([reported, estimated, unknown, subscription]);
  try {
    const trigger = page.container.querySelector("button")!;
    assert.ok(trigger.textContent?.endsWith("$2.00 / $10.00"));
    await click(trigger);
    const price = (id: string) => page.option(id)?.textContent?.match(/(List price: )?input .* tokens(, estimated)?/)?.[0];
    assert.equal(price(reported.id), "input 2.00, output 10.00 dollars per million tokens");
    assert.equal(price(estimated.id), "input 0.08, output 0.30 dollars per million tokens, estimated");
    assert.equal(price(unknown.id), undefined);
    assert.equal(price(subscription.id), "List price: input 0.08, output 0.30 dollars per million tokens, estimated");
    assert.equal(page.container.textContent?.split(messages.modelPrice.estimated).length, 2);
  } finally {
    await page.cleanup();
  }
  for (const [entries, legend] of [[[reported, unknown], true], [[{ ...unknown, id: reported.id }], false]] as const) {
    const other = await render([...entries]);
    try {
      await click(other.container.querySelector("button")!);
      const text = other.container.textContent ?? "";
      assert.equal(text.includes(messages.modelPrice.legend), legend);
      assert.equal(text.includes(messages.modelPrice.estimated), false);
    } finally {
      await other.cleanup();
    }
  }
});

test("choosing a model returns the focus to the picker, also after it was disabled for saving", async () => {
  let finishSaving = () => {};
  function SavingPicker() {
    const [saving, setSaving] = useState(false);
    useEffect(() => {
      finishSaving = () => setSaving(false);
    }, []);
    return <ModelPicker value={null} entries={[SONNET]} onChange={() => setSaving(true)} disabled={saving} defaultLabel="Default" />;
  }
  const page = await renderFor({ connected: true }, <SavingPicker />);
  try {
    const trigger = page.container.querySelector("button")!;
    await click(trigger);
    const option = page.option(SONNET.id) as HTMLButtonElement;
    await runInAct(() => option.focus());
    await click(option);
    assert.equal(document.activeElement === trigger, false);
    await runInAct(finishSaving);
    assert.equal(document.activeElement === trigger, true);
  } finally {
    await page.cleanup();
  }
});

test("a locked model is not suggested for /model, but its complete ID is sent as typed", async () => {
  const locked = { ...CODEX, id: CUSTOM_CODEX };
  const usable = { id: "proxy:gpt-5.5-mini", provider: "openai-chat", name: "gpt-5.5-mini" };
  const sent: string[] = [];
  const page = await renderFor({ connected: false }, (
    <ChatInput sessionId="s1" onSend={(content) => { sent.push(content); }} connected agentName="carapace" availableModelEntries={[locked, usable]} />
  ));
  try {
    const textarea = page.container.querySelector("textarea")!;
    const type = (value: string) => runInAct(() => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")?.set?.call(textarea, value);
      textarea.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    await type("/model proxy:gpt");
    const text = page.container.textContent ?? "";
    assert.ok(text.includes(usable.id));
    assert.equal(text.replaceAll(usable.id, "").includes(locked.id), false);

    await type(`/model ${locked.id}`);
    await runInAct(() => { textarea.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true })); });
    assert.deepEqual(sent, [`/model ${locked.id}`]);
  } finally {
    await page.cleanup();
  }
});

function Notice({ session }: { session?: SessionInfo | null }) {
  const locked = useLockedRoles(session);
  return locked.length > 0 ? <LockedModelNotice locked={locked} /> : <>usable</>;
}

test("the notice covers inherited and chosen models", async () => {
  const session = (agent: string | null, sentinel: string | null) => ({ agent_model_name: agent, sentinel_model_name: sentinel }) as SessionInfo;
  const codexDefaults = { agent: CODEX.id, sentinel: CODEX.id };
  const cases: [string, React.ReactNode, { agent: string; sentinel: string } | undefined, RegExp][] = [
    ["new session, own sentinel default", <Notice key="1" />, codexDefaults, /^The agent model openai-codex:gpt-5\.5 runs on/],
    ["session without own models", <Notice key="2" session={session(null, null)} />, codexDefaults, /^The agent and sentinel models run on/],
    ["session with a locked sentinel", <Notice key="3" session={session(null, CODEX.id)} />, undefined, /^The sentinel model openai-codex/],
    ["session that overrides the locked defaults", <Notice key="4" session={session(SONNET.id, SONNET.id)} />, codexDefaults, /^usable$/],
    ["default that is no longer offered", <Notice key="6" session={session(null, null)} />, { agent: GONE_CODEX, sentinel: SONNET.id }, /^The agent model codex-legacy runs on/],
    ["session not loaded yet", <Notice key="5" session={null} />, codexDefaults, /^usable$/],
  ];
  for (const [name, node, defaults, expected] of cases) {
    const page = await renderFor({ connected: false }, node, defaults);
    try {
      assert.match(page.container.textContent ?? "", expected, name);
    } finally {
      await page.cleanup();
    }
  }
});

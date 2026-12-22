import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";
import { useEffect, useState } from "react";

import messages from "../../messages/en.json";
import { effectiveDefaults } from "../../test/default-models";
import { click, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";
import type { AvailableModelInfo } from "@/lib/api";
import type { SessionInfo } from "@/lib/types";

import { ChatInput } from "./chat-input";
import { ChatGptConnectionProvider, useLockedRoles } from "./chatgpt-connection";
import { LockedModelNotice } from "./locked-model-notice";
import { ModelPicker, withSelectedModelOption } from "./model-picker";
import { RoleModelRow } from "./role-model-row";
import { SessionModels } from "./session-models";

const SERVER = "https://carapace.example.test";
const CODEX = { id: "openai-codex:gpt-5.5", prefix: "openai-codex", provider: "openai-codex", name: "gpt-5.5" };
/** An ID says nothing about the provider. */
const CUSTOM_CODEX = "proxy:gpt-5.5";
/** Needs a subscription as well, but is no longer offered to anyone. */
const GONE_CODEX = "codex-legacy";
const SONNET = { id: "anthropic:claude-sonnet-4-6", prefix: "anthropic", provider: "anthropic", name: "claude-sonnet-4-6" };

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
      effective_default_models: effectiveDefaults({ sentinel: SONNET.id }, platformModels),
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
    /** By the ID without its connection's prefix. */
    option: (id: string) => (
      Array.from(view.container.querySelectorAll("[role=group] [role=option]")).find((option) => option.querySelector(".font-medium")?.textContent === id)
    ),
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
    const locked = page.option(CODEX.name)!;
    assert.equal(locked.getAttribute("aria-disabled"), "true");
    assert.equal(document.getElementById(locked.getAttribute("aria-describedby")!)?.textContent, messages.modelPicker.subscriptionHint);
    assert.equal(page.container.querySelector("a")?.getAttribute("href"), "/settings/account#chatgpt");
    assert.equal(page.option(SONNET.name)?.hasAttribute("aria-disabled"), false);
    await click(locked);
    assert.deepEqual(chosen, []);

    connection.connected = true;
    await runInAct(() => { window.dispatchEvent(new window.Event("focus")); });
    await settle();
    await settle();
    // Not compared to null: on failure, assert would inspect the element and with it the whole React tree.
    assert.equal(page.container.querySelectorAll("a").length, 0);
    await click(page.option(CODEX.name)!);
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
      assert.equal(page.option(CODEX.name)?.hasAttribute("aria-disabled"), false);
    } finally {
      await page.cleanup();
    }
  }
});

test("prices are told apart as reported, estimated and unknown, and the list explains them once", async () => {
  const cheap = { input: "0.0750000", output: "0.3000000" };
  const reported = { ...SONNET, price: { input: "2.0000000", output: "10.0000000" } };
  const estimated = { id: "proxy:estimated", prefix: "proxy", provider: "openai-chat", name: "estimated", estimated_price: cheap };
  const unknown = { id: "proxy:unknown", prefix: "proxy", provider: "openai-chat", name: "unknown" };
  const subscription = { ...CODEX, estimated_price: cheap };
  const render = (entries: AvailableModelInfo[]) => renderFor({ connected: true }, (
    <ModelPicker value={reported.id} entries={entries} onChange={() => undefined} disabled={false} defaultLabel="Default" />
  ));
  const page = await render([reported, estimated, unknown, subscription]);
  try {
    const trigger = page.container.querySelector("button")!;
    assert.ok(trigger.textContent?.endsWith("$2.00 / $10.00"));
    await click(trigger);
    const price = (name: string) => page.option(name)?.textContent?.match(/(List price: )?input .* tokens(, estimated)?/)?.[0];
    assert.equal(price(reported.name), "input $2.00, output $10.00 per million tokens");
    assert.equal(price(estimated.name), "input $0.08, output $0.30 per million tokens, estimated");
    assert.equal(price(unknown.name), undefined);
    assert.equal(price(subscription.name), "List price: input $0.08, output $0.30 per million tokens, estimated");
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

/** Every group with its options, by what identifies them: the rest of the ID, and the provider's name where it differs. */
function groups(container: HTMLElement): [string | null, (string | undefined)[]][] {
  return Array.from(container.querySelectorAll("[role=group]")).map((group) => [
    group.getAttribute("aria-label"),
    Array.from(group.querySelectorAll("[role=option]")).map((option) => option.querySelector(".font-mono")?.textContent ?? undefined),
  ]);
}

const MANY: AvailableModelInfo[] = [
  { id: "proxy:gemini-3.5-flash-lite", prefix: "proxy", provider: "openai-chat", name: "google/gemini-3.5-flash-lite", max_input_tokens: 1_000_000 },
  { id: "proxy:gemini-3.5-flash", prefix: "proxy", provider: "openai-chat", name: "gemini-3.5-flash" },
  { id: "proxy:gemini-3.5-flash-off", prefix: "proxy", provider: "openai-chat", name: "gemini-3.5-flash" },
  { ...CODEX, estimated_price: { input: "5", output: "30" } },
  // Migrated models keep their IDs, whatever their connection is called.
  { id: "openai-chat:small", prefix: "a-example-com", provider: "openai-chat", name: "small" },
  { id: "legacy", prefix: "a-example-com", provider: "openai-chat", name: "legacy" },
  { id: "openai-chat:large", prefix: "b-example-com", provider: "openai-chat", name: "large" },
  { id: "fast:v2", prefix: "b-example-com", provider: "openai-chat", name: "fast:v2" },
];

test("models are grouped by connection in the server's order, and rows leave out what the group says", async () => {
  const page = await renderFor({ connected: true }, (
    <ModelPicker value="gone:old" entries={withSelectedModelOption(MANY, "gone:old")} onChange={() => undefined} disabled={false} defaultLabel="Default" />
  ));
  try {
    const trigger = page.container.querySelector("button")!;
    assert.equal(trigger.textContent, "gone:old");
    await click(trigger);
    assert.deepEqual(groups(page.container), [
      ["proxy", ["gemini-3.5-flash-lite google/gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.5-flash-off"]],
      ["openai-codex · List prices", ["gpt-5.5"]],
      ["a-example-com", ["openai-chat:small", "legacy"]],
      ["b-example-com", ["openai-chat:large", "fast:v2"]],
      ["Other", ["gone:old"]],
    ]);
    const search = async (query: string) => {
      await setInputValue(page.container.querySelector("input")!, query);
      return groups(page.container).flatMap(([, options]) => options.map((option) => option?.split(" ")[0]));
    };
    assert.deepEqual(await search("Google  LITE"), ["gemini-3.5-flash-lite"]);
    assert.deepEqual(await search("b-example v2"), ["fast:v2"]);
    assert.deepEqual(await search("lite v2"), []);
  } finally {
    await page.cleanup();
  }
});

test("the default names the models that apply, closed and in the list", async () => {
  const defaultModels = [{ id: "proxy:gemini-3.5-flash", label: "Digests" }, { id: "gone:old" }];
  const page = await renderFor({ connected: true }, (
    <ModelPicker value={null} entries={MANY} onChange={() => undefined} disabled={false} defaultLabel="Default" defaultModels={defaultModels} />
  ));
  try {
    const shown = "DefaultDigests: proxy:gemini-3.5-flashgone:old";
    const trigger = page.container.querySelector("button")!;
    assert.equal(trigger.textContent, shown);
    await click(trigger);
    assert.equal(page.container.querySelector("[role=option]")?.textContent, shown);
  } finally {
    await page.cleanup();
  }
});

test("a session without a selection names the user's own default, or else the platform's", async () => {
  const session = { agent_model_name: null, sentinel_model_name: null } as SessionInfo;
  const page = await renderFor({ connected: true }, (
    <SessionModels
      session={session}
      entries={[SONNET]}
      defaults={effectiveDefaults({ agent: "anthropic:own" })}
      linked={false}
      onToggleLinked={() => undefined}
      onChange={() => undefined}
      disabled={false}
      error={null}
    />
  ));
  try {
    const pickers = Array.from(page.container.querySelectorAll("button[aria-haspopup=listbox]")).map((picker) => picker.textContent);
    assert.deepEqual(pickers, ["Defaultanthropic:own", "Platform defaultanthropic:guard"]);
  } finally {
    await page.cleanup();
  }
});

test("a role's picker is named by the role and described by what it does", async () => {
  const page = await renderFor({ connected: true }, (
    <RoleModelRow role="sentinel" label="Sentinel" value={SONNET.id} entries={[SONNET]} onChange={() => undefined} disabled={false} defaultLabel="Default" />
  ));
  try {
    const trigger = page.container.querySelector("button")!;
    const texts = (attribute: string) => trigger.getAttribute(attribute)?.split(" ").map((id) => document.getElementById(id)?.textContent);
    assert.deepEqual(texts("aria-labelledby"), ["Sentinel", trigger.textContent]);
    assert.deepEqual(texts("aria-describedby"), [messages.modelRoles.sentinel]);
  } finally {
    await page.cleanup();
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
    const option = page.option(SONNET.name) as HTMLButtonElement;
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
  const usable = { id: "proxy:gpt-5.5-mini", prefix: "proxy", provider: "openai-chat", name: "gpt-5.5-mini" };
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
    ["session on the defaults, own sentinel default", <Notice key="2" session={session(null, null)} />, codexDefaults, /^The agent model openai-codex/],
    ["session with both locked", <Notice key="7" session={session(null, CODEX.id)} />, codexDefaults, /^The agent and sentinel models run on/],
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

import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { click, flushReact, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";

import type { PlatformConnectionInfo } from "@/lib/api";
import { AdminModelsView, type ModelDraft, ModelRow, modelsFromDraft, sortModelDrafts } from "./admin-models-view";

function translate(key: string, values?: Record<string, string | number>): string {
  return values ? `${key} ${Object.values(values).join(" ")}` : key;
}

const connection = {
  prefix: "anthropic",
  type: "anthropic",
  name: "Anthropic",
  base_url: null,
  api: null,
  provider: "anthropic",
  api_key: { source: "env", value: "ANTHROPIC_API_KEY", configured: true },
  models: [],
} satisfies PlatformConnectionInfo;
const proxy = {
  ...connection,
  prefix: "proxy",
  type: "litellm",
  name: "LiteLLM proxy",
  base_url: "https://llm.example.com/v1",
  api: "chat",
  provider: "openai-chat",
  api_key: { source: "raw", value: null, configured: true },
} satisfies PlatformConnectionInfo;

const row: ModelDraft = {
  rowId: "model-1",
  id: null,
  connection: "anthropic",
  name: "claude-haiku-4-5",
  maxInputTokens: "",
  compactionThresholdTokens: "",
  thinking: "",
  thinkingBudgetTokens: "",
  vision: false,
  enabled: true,
};

function entriesFromDrafts(...models: ModelDraft[]) {
  return modelsFromDraft({ connections: [connection, proxy], models }, translate);
}

test("modelsFromDraft sends the compaction threshold, empty as null", () => {
  const [set, unset] = entriesFromDrafts({ ...row, compactionThresholdTokens: "90000" }, { ...row, name: "other" });
  assert.equal(set?.compaction_threshold_tokens, 90000);
  assert.equal(unset?.compaction_threshold_tokens, null);
});

test("modelsFromDraft sends a thinking budget only for connections that take one", () => {
  const [anthropic, proxied] = entriesFromDrafts(
    { ...row, thinkingBudgetTokens: "128" },
    { ...row, connection: "proxy", thinkingBudgetTokens: "128" },
  );
  assert.equal(anthropic?.thinking_budget_tokens, null);
  assert.equal(proxied?.thinking_budget_tokens, 128);
});

test("modelsFromDraft rejects a new model that would get the ID of another one", () => {
  const stored = { ...row, id: "anthropic:claude-haiku-4-5" };
  assert.throws(() => entriesFromDrafts(stored, row), /errors\.duplicateModel anthropic:claude-haiku-4-5/);
  assert.throws(() => entriesFromDrafts({ ...row, name: " " }), /errors\.nameRequired Anthropic/);
});

test("sortModelDrafts keeps new models first and sorts the stored ones by ID", () => {
  const ids = [null, "b:one", "A:two"];
  const sorted = sortModelDrafts(ids.map((id, index) => ({ ...row, id, rowId: String(index) })));
  assert.deepEqual(sorted.map((model) => model.id), [null, "A:two", "b:one"]);
});

test("ModelRow reopens incomplete rows after a manual collapse", async () => {
  const cleanup = installDom();
  try {
    const view = await renderReact(
      <ModelRow model={{ ...row, name: "" }} hasThinkingBudget disabled={false} onChange={() => undefined} onRemove={() => undefined} onCopy={() => undefined} t={translate} />,
    );
    try {
      const details = view.container.querySelector<HTMLDetailsElement>("details");
      assert.ok(details);
      assert.equal(details.open, true);
      await runInAct(() => {
        details.open = false;
        details.dispatchEvent(new window.Event("toggle", { bubbles: true }));
      });
      await flushReact();
      assert.equal(details.open, true);
    } finally {
      await view.unmount();
    }
  } finally {
    cleanup();
  }
});

/** The page on a stubbed API that answers each request with what *respond* returns for it. */
async function withPage(
  respond: (method: string, path: string, body: unknown) => Response,
  run: (container: HTMLElement) => Promise<void>,
): Promise<void> {
  const cleanup = installDom();
  const originalFetch = globalThis.fetch;
  // jsdom has no modal dialogs.
  window.HTMLDialogElement.prototype.showModal = function showModal() { this.open = true; };
  window.HTMLDialogElement.prototype.close = function close() {
    this.open = false;
    this.dispatchEvent(new window.Event("close"));
  };
  window.confirm = () => true;
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input)).pathname.replace("/api/admin/platform/", "");
    return respond(init?.method ?? "GET", path, init?.body ? JSON.parse(String(init.body)) : null);
  };
  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
        <AdminModelsView server="https://carapace.example.test" token="" />
      </NextIntlClientProvider>,
    );
    try {
      await settle();
      await run(view.container);
    } finally {
      await view.unmount();
    }
  } finally {
    globalThis.fetch = originalFetch;
    cleanup();
  }
}

// The form loads in a timer, and every request resolves after it.
const settle = () => runInAct(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));

function button(container: HTMLElement, label: string): HTMLButtonElement {
  const found = Array.from(container.querySelectorAll("button")).find((item) => (item.getAttribute("aria-label") ?? item.textContent) === label);
  assert.ok(found, `no button ${label}`);
  return found;
}

function field(container: HTMLElement, label: string): HTMLInputElement {
  const found = Array.from(container.querySelectorAll("dialog label")).find((item) => item.textContent === label)?.querySelector("input");
  assert.ok(found, `no field ${label}`);
  return found;
}

const model = { id: "proxy:large", name: "large", vision: false, enabled: true };

test("the page groups models by connection and shows where the key comes from, never the key", async () => {
  const catalog = { connections: [{ ...connection, name: "Claude" }, { ...proxy, models: [model] }] };
  await withPage(() => Response.json(catalog), async (container) => {
    const [claude, litellm] = Array.from(container.querySelectorAll("section"));
    assert.match(claude?.textContent ?? "", /ClaudeAnthropicANTHROPIC_API_KEY.*No models yet\./);
    assert.match(litellm?.textContent ?? "", /LiteLLM proxyLiteLLM · llm\.example\.comKey stored.*proxy:large/);
  });
});

test("adding a connection sends the suggested prefix and keeps unsaved model edits", async () => {
  const requests: unknown[] = [];
  await withPage((method, path, body) => {
    if (method !== "GET") requests.push({ method, path, body });
    const added = { ...proxy, prefix: "proxy-2", name: "LiteLLM" };
    return Response.json({ connections: method === "GET" ? [{ ...proxy, models: [model] }] : [proxy, added] });
  }, async (container) => {
    await click(container.querySelector("[aria-label='Vision'], button[role=switch]")!);
    await click(button(container, "Add connection"));
    await setInputValue(field(container, "Base URL"), "https://other.example.com");
    await setInputValue(container.querySelector<HTMLInputElement>("dialog input[type=password]")!, "secret");
    await click(button(container, "Add"));
    await settle();

    assert.deepEqual(requests, [{
      method: "POST",
      path: "connections",
      body: { type: "litellm", name: "LiteLLM", base_url: "https://other.example.com", api: "chat", api_key: { source: "raw", value: "secret" }, prefix: "proxy-2" },
    }]);
    assert.equal(container.querySelector("dialog"), null);
    assert.equal(container.querySelectorAll("section").length, 2);
    assert.equal(container.querySelector("button[role=switch]")?.getAttribute("aria-checked"), "true");
    assert.equal(button(container, "Save").disabled, false);
  });
});

test("editing a connection without a new key leaves the stored one alone, and a rejection stays in the dialog", async () => {
  const requests: unknown[] = [];
  await withPage((method, path, body) => {
    if (method === "GET") return Response.json({ connections: [proxy] });
    requests.push({ path, body });
    return Response.json({ detail: "The base URL must start with http:// or https:// and name a host." }, { status: 422 });
  }, async (container) => {
    await click(button(container, "Edit connection LiteLLM proxy"));
    // Only the switch between the two self-hosted types is offered.
    assert.deepEqual(Array.from(container.querySelectorAll<HTMLInputElement>("input[name=connection-type]")).map((input) => input.value), ["litellm", "openai-compatible"]);
    await setInputValue(field(container, "Base URL"), "llm.example.com");
    await click(button(container.querySelector("dialog")!, "Save"));
    await settle();

    assert.deepEqual(requests, [{ path: "connections/proxy", body: { type: "litellm", name: "LiteLLM proxy", base_url: "llm.example.com", api: "chat" } }]);
    assert.match(container.querySelector("dialog [role=alert]")?.textContent ?? "", /must start with http/);
  });
});

test("a connection that a role uses stays, with the server's reason", async () => {
  await withPage((method) => method === "GET"
    ? Response.json({ connections: [{ ...proxy, models: [model] }] })
    : Response.json({ detail: "The agent role uses 'proxy:large', which is not in the model catalog." }, { status: 422 }),
  async (container) => {
    await click(button(container, "Remove connection LiteLLM proxy"));
    await settle();
    assert.match(container.querySelector("section [role=alert]")?.textContent ?? "", /The agent role uses 'proxy:large'/);
    assert.match(container.textContent ?? "", /proxy:large/);
  });
});

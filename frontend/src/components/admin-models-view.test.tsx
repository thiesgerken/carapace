import assert from "node:assert/strict";
import test from "node:test";
import { createTranslator, NextIntlClientProvider } from "next-intl";

import german from "../../messages/de.json";
import english from "../../messages/en.json";
import { click, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";

import type { PlatformConnectionInfo, PlatformModelEntryInfo } from "@/lib/api";
import type { OfferedModel } from "@/lib/model-catalog";
import { AdminModelsView } from "./admin-models-view";

const connection = {
  prefix: "anthropic",
  type: "anthropic",
  name: "Anthropic",
  base_url: null,
  api: null,
  provider: "anthropic",
  api_key: { source: "env", value: "ANTHROPIC_API_KEY", configured: true },
  enabled: true,
  users: null,
  has_catalog: false,
  sync: null,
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

const chatgpt = {
  ...connection,
  prefix: "openai-codex",
  type: "chatgpt",
  name: "ChatGPT subscription",
  provider: "openai-codex",
  api_key: { source: null, value: null, configured: false },
  users: { connected: ["ada", "grace"], total: 3 },
} satisfies PlatformConnectionInfo;

const model = {
  id: "proxy:large",
  name: "large",
  max_input_tokens: null,
  compaction_threshold_tokens: null,
  thinking: null,
  thinking_budget_tokens: null,
  vision: false,
  enabled: true,
  catalog: null,
  estimated_price: null,
  gone: false,
} satisfies PlatformModelEntryInfo;

const listed = { ...proxy, has_catalog: true };
const offered = {
  name: "gemini/gemini-3.5-flash",
  kind: "chat",
  context_window: 1_000_000,
  vision: true,
  tools: true,
  thinking: true,
  thinking_optional: false,
  thinking_efforts: ["low", "high", "max"],
  price: null,
  estimated_price: null,
} satisfies OfferedModel;

const defaults = {
  default_models: { agent: "proxy:agent", sentinel: "proxy:agent", title: "proxy:agent", compaction: null, memory_low: null, memory_high: null },
  default_budget: {},
  compaction: { keep_turns: 8, verbatim_tool_turns: 4, tool_output_floor_tokens: 4000 },
};

/** The page on a stubbed API that answers each request for the catalog with what *respond* returns for it. */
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
    if (path === "defaults") return Response.json(defaults);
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

function row(container: HTMLElement, id: string): HTMLButtonElement {
  const found = Array.from(container.querySelectorAll<HTMLButtonElement>("li button")).find((item) => item.textContent?.startsWith(id));
  assert.ok(found, `no row ${id}`);
  return found;
}

test("the page groups models by connection and shows where the key comes from, never the key", async () => {
  const catalog = { connections: [{ ...connection, name: "Claude" }, { ...proxy, models: [model] }] };
  await withPage(() => Response.json(catalog), async (container) => {
    const [claude, litellm] = Array.from(container.querySelectorAll("section"));
    assert.match(claude?.textContent ?? "", /ClaudeAnthropic\s· API key from the environment variable ANTHROPIC_API_KEYModelNo models yet\./);
    assert.match(litellm?.textContent ?? "", /LiteLLM proxyLiteLLM\s· llm\.example\.comModelproxy:large/);
  });
});

test("adding a connection sends the suggested prefix and shows the new catalog", async () => {
  const requests: unknown[] = [];
  await withPage((method, path, body) => {
    if (method !== "GET") requests.push({ method, path, body });
    const added = { ...proxy, prefix: "proxy-2", name: "LiteLLM" };
    return Response.json(method === "GET" ? { connections: [{ ...proxy, models: [model] }] } : { connections: [proxy, added], offered: null });
  }, async (container) => {
    await click(button(container, "Add connection"));
    await setInputValue(field(container, "Base URL"), "https://other.example.com");
    await setInputValue(container.querySelector<HTMLInputElement>("dialog input[type=password]")!, "secret");
    await click(button(container, "Add"));
    await settle();

    assert.deepEqual(requests, [{
      method: "POST",
      path: "connections",
      body: { type: "litellm", name: "LiteLLM", base_url: "https://other.example.com", api: "chat", api_key: { source: "raw", value: "secret" }, enabled: true, prefix: "proxy-2" },
    }]);
    assert.equal(container.querySelectorAll("dialog").length, 0);
    assert.equal(container.querySelectorAll("section").length, 2);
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

    assert.deepEqual(requests, [{ path: "connections/proxy", body: { type: "litellm", name: "LiteLLM proxy", base_url: "llm.example.com", api: "chat", enabled: true } }]);
    assert.match(container.querySelector("dialog [role=alert]")?.textContent ?? "", /must start with http/);
  });
});

test("the dialog says which field the server rejects", async () => {
  const detail = [
    { type: "string_too_short", loc: ["body", "name"], msg: "String should have at least 1 character" },
    { type: "value_error", loc: ["body", "api_key", "value"], msg: "Value error, must not be empty" },
  ];
  await withPage((method) => method === "GET" ? Response.json({ connections: [proxy] }) : Response.json({ detail }, { status: 422 }), async (container) => {
    await click(button(container, "Edit connection LiteLLM proxy"));
    await click(button(container, "Save"));
    await settle();
    assert.equal(
      container.querySelector("dialog [role=alert]")?.textContent,
      "name: String should have at least 1 character; api_key.value: must not be empty",
    );
  });
});

test("another server needs its own key, another path keeps the stored one", async () => {
  const requests: unknown[] = [];
  await withPage((method, _path, body) => {
    if (method !== "GET") requests.push(body);
    return Response.json({ connections: [proxy] });
  }, async (container) => {
    const input = { type: "litellm", name: "LiteLLM proxy", api: "chat", enabled: true };
    const key = () => container.querySelector<HTMLInputElement>("dialog input[type=password]")!;
    const save = async () => { await click(button(container.querySelector("dialog")!, "Save")); await settle(); };

    await click(button(container, "Edit connection LiteLLM proxy"));
    await setInputValue(field(container, "Base URL"), "https://llm.example.com");
    assert.equal(key().placeholder, "Keep the stored key");
    await save();
    assert.deepEqual(requests.splice(0), [{ ...input, base_url: "https://llm.example.com" }]);

    await click(button(container, "Edit connection LiteLLM proxy"));
    await setInputValue(field(container, "Base URL"), "https://llm.example.com:8443/v1");
    assert.equal(key().placeholder, "API key");
    assert.match(container.querySelector("dialog")?.textContent ?? "", /points to another server/);
    await save();
    assert.deepEqual(requests, []);

    await setInputValue(key(), "new-secret");
    await save();
    assert.deepEqual(requests, [{ ...input, base_url: "https://llm.example.com:8443/v1", api_key: { source: "raw", value: "new-secret" } }]);
  });
});

test("removing a connection is in its dialog, asks first and shows why it was refused", async () => {
  const requests: unknown[] = [];
  await withPage((method, path) => {
    if (method === "GET") return Response.json({ connections: [{ ...proxy, enabled: false, models: [model] }, connection] });
    requests.push({ method, path });
    return requests.length === 1 ? Response.json({ detail: "not now" }, { status: 422 }) : Response.json({ connections: [connection] });
  }, async (container) => {
    const asked: (string | undefined)[] = [];
    let answer = false;
    window.confirm = (question) => { asked.push(question); return answer; };
    await click(button(container, "Edit connection LiteLLM proxy"));
    await click(button(container, "Remove connection"));
    assert.deepEqual(asked, ['Remove connection "LiteLLM proxy" and its model? This cannot be undone.']);
    assert.deepEqual(requests, []);

    answer = true;
    await click(button(container, "Remove connection"));
    await settle();
    assert.equal(container.querySelector("dialog [role=alert]")?.textContent, "not now");
    await click(button(container, "Remove connection"));
    await settle();
    assert.deepEqual(requests, Array(2).fill({ method: "DELETE", path: "connections/proxy" }));
    assert.equal(container.querySelectorAll("dialog").length, 0);
    assert.deepEqual(Array.from(container.querySelectorAll("section")).map((item) => item.getAttribute("aria-label")), ["Anthropic"]);

    await click(button(container, "Add connection"));
    assert.doesNotMatch(container.querySelector("dialog")?.textContent ?? "", /Remove connection/);
  });
});

test("every connection has its actions in the same order, and a disabled one only editing", async () => {
  const connections = [listed, connection, { ...listed, prefix: "off", name: "Off", enabled: false }];
  await withPage(() => Response.json({ connections }), async (container) => {
    const actions = Array.from(container.querySelectorAll("section")).map((section) =>
      Array.from(section.querySelectorAll("button")).map((item) => item.getAttribute("aria-label")));
    assert.deepEqual(actions, [
      ["Sync LiteLLM proxy now", "Edit connection LiteLLM proxy", "Models"],
      ["Edit connection Anthropic", "Model"],
      ["Edit connection Off"],
    ]);
  });
});

test("a row names only what deviates: another provider name, roles, thinking and disabled", async () => {
  const models = [
    { ...model, id: "proxy:agent", name: "agent" },
    { ...model, id: "proxy:off", name: "vendor/off", thinking: false, enabled: false, max_input_tokens: 1_000_000 },
    { ...model, id: "legacy", name: "legacy", thinking: "high", thinking_budget_tokens: 2048 },
  ];
  await withPage(() => Response.json({ connections: [{ ...proxy, models }] }), async (container) => {
    assert.deepEqual(Array.from(container.querySelectorAll("li button")).map((item) => item.textContent), [
      "proxy:agentAgentSentinelTitle200k tokens",
      "proxy:offvendor/offThinking offDisabled1M tokens",
      "legacyThinking: High, 2k tokens200k tokens",
    ]);
  });
});

test("the search filters models across connections and hides connections without a match", async () => {
  const connections = [
    { ...proxy, models: [model, { ...model, id: "proxy:tiny", name: "vendor/tiny" }] },
    { ...connection, models: [{ ...model, id: "anthropic:claude", name: "claude" }] },
  ];
  await withPage(() => Response.json({ connections }), async (container) => {
    const search = container.querySelector<HTMLInputElement>("input[type=search]")!;
    await setInputValue(search, "tiny Vendor");
    assert.deepEqual(Array.from(container.querySelectorAll("section")).map((item) => item.getAttribute("aria-label")), ["LiteLLM proxy"]);
    assert.equal(container.querySelectorAll("li").length, 1);
    await setInputValue(search, "nothing");
    assert.match(container.textContent ?? "", /No model matches\./);
  });
});

test("the ChatGPT connection says that users sign in on their own, and who did", async () => {
  await withPage(() => Response.json({ connections: [chatgpt] }), async (container) => {
    assert.match(container.querySelector("section")?.textContent ?? "", /Every user signs in with their own subscription/);
    const badge = button(container, "Set up for 2 of 3 users");
    assert.equal(container.querySelector(`[id="${badge.getAttribute("aria-describedby")}"]`)?.textContent, "ada, grace");
  });
});

test("the number of users who signed in follows the grammar of the language", () => {
  const namespace = "platformSettings.connection";
  const en = createTranslator({ locale: "en", messages: english, namespace });
  const de = createTranslator({ locale: "de", messages: german, namespace });
  const counts = [{ connected: 1, total: 1 }, { connected: 1, total: 2 }];
  assert.deepEqual(counts.map((count) => en("users", count)), ["Set up for 1 of 1 user", "Set up for 1 of 2 users"]);
  assert.deepEqual(counts.map((count) => de("users", count)), ["Eingerichtet für 1 von 1 Benutzer", "Eingerichtet für 1 von 2 Benutzern"]);
});

test("the panel saves one model and keeps a rejection open", async () => {
  const requests: unknown[] = [];
  await withPage((method, path, body) => {
    if (method === "GET") return Response.json({ connections: [{ ...proxy, models: [model] }] });
    requests.push({ method, path, body });
    if (requests.length === 1) return Response.json({ detail: "model 'proxy:large': too small" }, { status: 422 });
    return Response.json({ connections: [{ ...proxy, models: [{ ...model, enabled: false }] }] });
  }, async (container) => {
    await click(row(container, "proxy:large"));
    await setInputValue(field(container, "Max input tokens"), "50000");
    await click(container.querySelector("dialog input[value=high]")!);
    await click(Array.from(container.querySelectorAll("dialog [role=switch]")).at(-1)!);
    await click(button(container, "Save"));
    await settle();
    assert.equal(container.querySelector("dialog [role=alert]")?.textContent, "model 'proxy:large': too small");
    await click(button(container, "Save"));
    await settle();

    const body = { max_input_tokens: 50_000, compaction_threshold_tokens: null, thinking: "high", thinking_budget_tokens: null, vision: false, enabled: false };
    assert.deepEqual(requests, Array(2).fill({ method: "PUT", path: "models/proxy%3Alarge", body }));
    assert.equal(container.querySelectorAll("dialog").length, 0);
    assert.match(row(container, "proxy:large").textContent ?? "", /Disabled/);
  });
});

test("a variant takes the settings of its model and needs a suffix", async () => {
  const requests: unknown[] = [];
  await withPage((method, path, body) => {
    if (method !== "GET") requests.push({ method, path, body });
    return Response.json({ connections: [{ ...proxy, models: [{ ...model, vision: true }] }] });
  }, async (container) => {
    await click(row(container, "proxy:large"));
    await click(button(container, "Add variant"));
    const suffix = field(container, "ID suffix");
    assert.equal(suffix.required, true);
    await setInputValue(suffix, "none");
    assert.match(container.querySelector("dialog")?.textContent ?? "", /proxy:large-none/);
    await click(container.querySelector("dialog input[value=false]")!);
    await click(button(container, "Add"));
    await settle();

    const { id: _id, catalog: _catalog, estimated_price: _estimatedPrice, gone: _gone, ...settings } = model;
    assert.deepEqual(requests, [{ method: "POST", path: "models", body: { connection: "proxy", models: [{ ...settings, thinking: false, vision: true, id_suffix: "none" }] } }]);
  });
});

test("a model with a role can't be disabled or removed, and the panel names the role", async () => {
  await withPage(() => Response.json({ connections: [{ ...proxy, models: [{ ...model, id: "proxy:agent", name: "agent" }] }] }), async (container) => {
    await click(row(container, "proxy:agent"));
    assert.equal(button(container, "Remove").disabled, true);
    assert.equal(Array.from(container.querySelectorAll<HTMLButtonElement>("dialog [role=switch]")).at(-1)?.disabled, true);
    assert.match(container.querySelector("dialog")?.textContent ?? "", /Used for: Agent, Sentinel, Title\./);
  });
});

test("removing a model asks first and takes over the new catalog", async () => {
  await withPage((method, path) => {
    if (method === "DELETE") assert.equal(path, "models/proxy%3Alarge");
    return Response.json({ connections: [{ ...proxy, models: method === "GET" ? [model] : [] }] });
  }, async (container) => {
    await click(row(container, "proxy:large"));
    await click(button(container, "Remove"));
    await settle();
    assert.equal(container.querySelectorAll("li, dialog").length, 0);
  });
});

test("a new connection with a catalog goes on with picking its models", async () => {
  const requests: unknown[] = [];
  await withPage((method, path, body) => {
    if (method !== "GET") requests.push({ path, body });
    // The server has just read the list to check the connection. Some proxies take seconds to answer it again.
    assert.notEqual(path, "connections/proxy/catalog");
    if (path === "connections") return Response.json({ connections: [listed], offered: [offered, { ...offered, name: "small", context_window: 32_000 }] });
    return Response.json({ connections: method === "GET" ? [] : [listed] });
  }, async (container) => {
    await click(button(container, "Add connection"));
    await setInputValue(field(container, "Base URL"), "https://llm.example.com");
    await setInputValue(container.querySelector<HTMLInputElement>("dialog input[type=password]")!, "secret");
    await click(button(container, "Add"));
    await settle();

    assert.equal(container.querySelectorAll("dialog").length, 1);
    assert.match(container.querySelector("dialog")?.textContent ?? "", /LiteLLM proxy · 2 models offered/);
    for (const box of container.querySelectorAll("dialog li input")) await click(box);
    await click(button(container, "Add 2 models"));
    await settle();
    assert.deepEqual(requests.slice(1), [{
      path: "models",
      body: { connection: "proxy", models: [{ name: offered.name }, { name: "small" }] },
    }]);
    assert.equal(container.querySelectorAll("dialog").length, 0);
  });
});

test("a row names the reported window only where it reads differently from the one that applies", async () => {
  const limited = (max_input_tokens: number | null, context_window: number) => (
    { ...model, id: `proxy:${max_input_tokens}`, max_input_tokens, catalog: { ...offered, context_window } }
  );
  const models = [limited(1_000_000, 1_048_576), limited(200_000, 1_048_576), limited(null, 1_048_576)];
  await withPage(() => Response.json({ connections: [{ ...listed, models }] }), async (container) => {
    assert.deepEqual(Array.from(container.querySelectorAll("li button")).map((item) => item.textContent), [
      "proxy:1000000large1M tokens", "proxy:200000large200k of 1M tokens", "proxy:nulllarge1M tokens",
    ]);
  });
});

test("the list shows prices where they are known, explains them once, and names list prices", async () => {
  const cheap = { input: "0.0750000", output: "0.3000000" };
  const models = [
    { ...model, catalog: { ...offered, price: { input: "2.0000000", output: "10.0000000" } } },
    { ...model, id: "proxy:estimated", estimated_price: cheap },
    { ...model, id: "proxy:unknown" },
  ];
  const chatgpt = { ...proxy, prefix: "openai-codex", type: "chatgpt", name: "ChatGPT", models: [{ ...model, id: "openai-codex:gpt", estimated_price: cheap }] };
  const page = { connections: [{ ...listed, models }, chatgpt] };
  await withPage(() => Response.json(page), async (container) => {
    const price = (id: string) => row(container, id).textContent?.match(/(List price: )?input .* tokens(, estimated)?/)?.[0];
    assert.equal(price(model.id), "input $2.00, output $10.00 per million tokens");
    assert.equal(price("proxy:estimated"), "input $0.08, output $0.30 per million tokens, estimated");
    assert.equal(price("proxy:unknown"), undefined);
    assert.equal(price("openai-codex:gpt"), "List price: input $0.08, output $0.30 per million tokens, estimated");
    assert.equal(container.textContent?.match(/~\sestimated/g)?.length, 1);
    const [litellm, subscription] = Array.from(container.querySelectorAll("section"));
    assert.doesNotMatch(litellm.textContent ?? "", /\s· List\sprices/);
    assert.match(subscription.textContent ?? "", /\s· List\sprices/);
  });
  await withPage(() => Response.json({ connections: [{ ...listed, models: [model] }] }), async (container) => {
    assert.doesNotMatch(container.textContent ?? "", /per 1M|estimated/);
  });
});

test("the picker says why there is no catalog", async () => {
  await withPage((_method, path) => path === "models"
    ? Response.json({ connections: [listed] })
    : Response.json({ detail: "https://llm.example.com rejected the API key (HTTP 401)" }, { status: 422 }),
  async (container) => {
    await click(button(container, "Models"));
    await settle();
    assert.match(container.querySelector("dialog [role=alert]")?.textContent ?? "", /rejected the API key/);
  });
});

for (const type of ["litellm", "openai-compatible"] as const) test(`the panel warns about Claude behind a proxy (${type}) only while it is told to think`, async () => {
  const claude = { ...model, id: "proxy:claude", name: "anthropic/claude-sonnet-4-6", thinking: "low" } satisfies PlatformModelEntryInfo;
  await withPage(() => Response.json({ connections: [{ ...proxy, type, models: [claude, { ...model, thinking: "low" }] }] }), async (container) => {
    const warning = /Older Claude models behind a proxy/;
    await click(row(container, "proxy:claude"));
    assert.match(container.querySelector("dialog")?.textContent ?? "", warning);
    await click(container.querySelector("dialog input[type=radio][value=false]")!);
    assert.doesNotMatch(container.querySelector("dialog")?.textContent ?? "", warning);
    await click(button(container, "Close"));
    await click(row(container, "proxy:large"));
    assert.doesNotMatch(container.querySelector("dialog")?.textContent ?? "", warning);
  });
});

test("the panel tells the provider's values from overridden ones and resets to them", async () => {
  const requests: unknown[] = [];
  const stored = { ...model, id: `proxy:${offered.name}`, name: offered.name, max_input_tokens: 200_000, vision: null, catalog: offered };
  await withPage((method, path, body) => {
    if (method !== "GET") requests.push({ path, body });
    return Response.json({ connections: [{ ...listed, models: [stored] }] });
  }, async (container) => {
    const item = row(container, "proxy:gemini");
    assert.match(item.textContent ?? "", /200k of 1M tokens/);
    assert.ok(item.querySelector("[aria-label='Accepts image input']"));
    await click(item);
    assert.match(container.querySelector("dialog")?.textContent ?? "", /The provider reports 1,000,000 tokens\./);
    // It always thinks, and carapace has no "max".
    await setInputValue(field(container, "Thinking budget tokens"), "128");
    await click(button(container, "Reset Thinking budget tokens"));
    assert.deepEqual(Array.from(container.querySelectorAll<HTMLInputElement>("dialog input[type=radio]")).map((input) => input.value), ["default", "low", "high"]);

    await click(button(container, "Reset Max input tokens"));
    const vision = container.querySelector("dialog [role=switch]")!;
    assert.equal(vision.getAttribute("aria-checked"), "true");
    await click(vision);
    assert.ok(button(container, "Reset Vision"));
    await click(button(container, "Save"));
    await settle();
    assert.deepEqual(requests, [{
      path: "models/proxy%3Agemini/gemini-3.5-flash",
      body: { max_input_tokens: null, compaction_threshold_tokens: null, thinking: null, thinking_budget_tokens: null, vision: false, enabled: true },
    }]);
  });
});

test("the panel doesn't claim a provider's value where there is none", async () => {
  const catalog = { ...offered, context_window: null, vision: null, thinking: null, thinking_optional: null, thinking_efforts: null };
  await withPage(() => Response.json({ connections: [{ ...listed, models: [{ ...model, vision: null, catalog }] }] }), async (container) => {
    await click(row(container, "proxy:large"));
    const text = container.querySelector("dialog")?.textContent ?? "";
    assert.equal(text.match(/not reported by the provider/g)?.length, 3);
    assert.doesNotMatch(text, /from provider/);
  });
});

test("a connection shows its last sync, and one that fails says since when and why", async () => {
  const synced_at = new Date(Date.now() - 3 * 3_600_000).toISOString();
  const failed = { synced_at, unreachable_since: "2026-01-05T04:00:00Z", error: "https://llm.example.com did not answer within 20 seconds" };
  const ok = { ...listed, sync: { synced_at, unreachable_since: null, error: null } };
  let syncs = 0;
  await withPage((method, path) => {
    if (method === "POST") {
      assert.equal(path, "connections/proxy/sync");
      syncs += 1;
      return Response.json({ connections: [{ ...listed, sync: failed }] });
    }
    return Response.json({ connections: [ok, { ...listed, prefix: "new", name: "New" }, connection] });
  }, async (container) => {
    const [first, second, third] = Array.from(container.querySelectorAll("section")).map((item) => item.textContent ?? "");
    assert.match(first!, /Synced 3 hours ago/);
    assert.match(second!, /Not synced yet/);
    assert.doesNotMatch(third!, /sync/i);
    await click(button(container, "Sync LiteLLM proxy now"));
    await settle();
    assert.equal(syncs, 1);
    assert.match(container.querySelector("section")?.textContent ?? "", /Sync failing since Jan \d, \d+:\d\d.*did not answer within 20 seconds/);
    assert.equal(button(container, "Sync LiteLLM proxy now").disabled, false);
  });
});

test("a model that is gone keeps its roles, and the panel says what that means", async () => {
  const gone = { ...model, id: "proxy:agent", name: "agent", gone: true };
  await withPage(() => Response.json({ connections: [{ ...listed, models: [gone] }] }), async (container) => {
    const item = row(container, "proxy:agent");
    assert.match(item.textContent ?? "", /AgentSentinelTitleNo longer available/);
    await click(item);
    assert.match(container.querySelector("dialog")?.textContent ?? "", /Roles, sessions and automations that use it keep it/);
  });
});

test("a disabled connection is muted, shows no sync and takes no models", async () => {
  const sync = { synced_at: "2026-01-05T04:00:00Z", unreachable_since: null, error: null };
  const off = { ...listed, enabled: false, sync, models: [{ ...model, id: "proxy:own", name: "own", enabled: false }, model] };
  await withPage(() => Response.json({ connections: [off, { ...chatgpt, enabled: false }] }), async (container) => {
    const [section, subscription] = Array.from(container.querySelectorAll("section"));
    assert.match(section?.textContent ?? "", /^LiteLLM proxyDisabledLiteLLM/);
    assert.doesNotMatch(section?.textContent ?? "", /sync/i);
    assert.doesNotMatch(subscription?.textContent ?? "", /Set up for/);
    assert.equal(container.querySelectorAll("section button[aria-label=Models], section button[aria-label^=Sync]").length, 0);
    // The badge of a model is only about its own setting.
    assert.match(row(container, "proxy:own").textContent ?? "", /Disabled/);
    assert.doesNotMatch(row(container, "proxy:large").textContent ?? "", /Disabled/);

    await click(row(container, "proxy:large"));
    assert.ok(button(container, "Remove"));
    assert.doesNotMatch(container.querySelector("dialog")?.textContent ?? "", /Add variant/);
  });
});

test("a connection can't be disabled or removed while its models have roles, and the dialog names them", async () => {
  const requests: unknown[] = [];
  const used = { ...proxy, models: [{ ...model, id: "proxy:agent", name: "agent" }] };
  await withPage((method, path, body) => {
    if (method !== "GET") requests.push({ path, body });
    return Response.json({ connections: [used, connection] });
  }, async (container) => {
    const enabled = () => container.querySelector<HTMLButtonElement>("dialog [role=switch]")!;
    await click(button(container, "Edit connection LiteLLM proxy"));
    assert.equal(enabled().disabled, true);
    assert.equal(button(container, "Remove connection").disabled, true);
    assert.match(enabled().textContent ?? "", /Used for: Agent, Sentinel, Title\./);
    await click(button(container, "Cancel"));

    await click(button(container, "Edit connection Anthropic"));
    assert.equal(enabled().getAttribute("aria-checked"), "true");
    await click(enabled());
    await click(button(container, "Save"));
    await settle();
    assert.deepEqual(requests, [{
      path: "connections/anthropic",
      body: { type: "anthropic", name: "Anthropic", base_url: null, api: null, api_key: { source: "env", value: "ANTHROPIC_API_KEY" }, enabled: false },
    }]);

    // A new connection is there to be used.
    await click(button(container, "Add connection"));
    assert.equal(container.querySelectorAll("dialog [role=switch]").length, 0);
  });
});

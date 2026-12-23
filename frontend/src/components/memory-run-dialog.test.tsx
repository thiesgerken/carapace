import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { effectiveDefaults } from "../../test/default-models";
import { click, installDom, renderReact, runInAct } from "../../test/react-test-utils";
import type { MemoryStatus } from "@/lib/types";

import { MemoryRunDialog } from "./memory-run-dialog";
import { MemoryStatusProvider } from "./memory-status";

const SERVER = "https://carapace.example.test";

const STATUS: MemoryStatus = {
  auto_mode: false,
  timezone: "Europe/Berlin",
  day: { window_start: "2026-09-03T22:00:00Z", spent_cost_usd: "0", spent_equivalent_cost_usd: "0", spent_input_tokens: 0, limit_cost_usd: "1.00", limit_equivalent_cost_usd: null, limit_input_tokens: null },
  month: { window_start: "2026-08-31T22:00:00Z", spent_cost_usd: "0", spent_equivalent_cost_usd: "0", spent_input_tokens: 0, limit_cost_usd: "10.00", limit_equivalent_cost_usd: null, limit_input_tokens: null },
  queue: { pending: 0, queued: 0, running: 0, done: 0, failed: 2, cancelled: 0 },
  blocked: 0,
  models: { memory_low: "haiku", memory_high: "opus" },
  sessions_without_transcript: 0,
  outdated: { session_extract: 0, week_digest: 0, month_digest: 0 },
};

const SETTINGS = {
  server_defaults: { models: {}, budget: {}, memory_prompt_budget_tokens: 4000 },
  effective_default_models: effectiveDefaults({}, { memory_high: "opus" }),
  available_models: [],
  settings: { timezone: "UTC", default_models: {}, memory: { auto_mode: false, budget: {}, prompt_budget_tokens: null } },
};

const EMPTY_ESTIMATE = { task_count: 0, input_tokens: 0, output_tokens_cap: 0, cost_usd: "0", equivalent_cost_usd: "0", unpriced_count: 0, unestimated: 0, missing_dependencies: 0 };

test("a selection with nothing to run says so, and re-picking the current model keeps the estimate", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  // jsdom has no <dialog> modality.
  window.HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  let estimates = 0;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const path = new URL(String(input)).pathname;
    if (path === "/api/memory/tasks/estimate") estimates += 1;
    const body = {
      "/api/memory/status": STATUS,
      "/api/memory/tasks/estimate": EMPTY_ESTIMATE,
      "/api/models": [], "/api/user/settings": SETTINGS,
    }[path];
    assert.ok(body !== undefined, `unexpected request ${path}`);
    return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  }) as typeof fetch;

  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <MemoryStatusProvider server={SERVER}>
          <MemoryRunDialog server={SERVER} token="" selection={{ ids: [17, 18] }} kinds={["week_digest"]} onClose={() => {}} onQueued={() => {}} />
        </MemoryStatusProvider>
      </NextIntlClientProvider>,
    );
    const settle = () => runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));
    await settle();
    const text = () => view.container.textContent ?? "";
    const runButton = () => Array.from(view.container.querySelectorAll("button")).find((element) => element.textContent?.trim() === "Run");

    assert.match(text(), /Nothing to run in this selection\./);
    assert.equal(runButton()?.disabled, true);

    const trigger = Array.from(view.container.querySelectorAll("button")).find((element) => element.textContent === "Platform defaultopus");
    assert.ok(trigger);
    await click(trigger);
    await click(view.container.querySelector('[role="option"]')!);
    await settle();

    assert.doesNotMatch(text(), /Estimating/);
    assert.match(text(), /Nothing to run in this selection\./);
    assert.equal(estimates, 1);

    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("missing dependencies can be added to the selection before running", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  window.HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  const posted: { path: string; body: { include_dependencies?: boolean } }[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    if (init?.body) posted.push({ path, body: JSON.parse(String(init.body)) });
    const estimate = { task_count: 1, input_tokens: 1000, output_tokens_cap: 100, cost_usd: "0.01", equivalent_cost_usd: "0.01", unpriced_count: 0, unestimated: 0, missing_dependencies: 2 };
    const body = {
      "/api/memory/status": STATUS,
      "/api/memory/tasks/estimate": estimate,
      "/api/memory/tasks/run": { count: 3 },
      "/api/models": [], "/api/user/settings": SETTINGS,
    }[path];
    assert.ok(body !== undefined, `unexpected request ${path}`);
    return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  }) as typeof fetch;

  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <MemoryStatusProvider server={SERVER}>
          <MemoryRunDialog server={SERVER} token="" selection={{ ids: [17] }} kinds={["week_digest"]} onClose={() => {}} onQueued={() => {}} />
        </MemoryStatusProvider>
      </NextIntlClientProvider>,
    );
    const settle = () => runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));
    await settle();
    const button = (label: string) => Array.from(view.container.querySelectorAll("button")).find((element) => element.textContent?.trim() === label);

    assert.match(view.container.textContent ?? "", /2 pending or failed sources outside the selection/);
    await click(button("Add 2 dependencies")!);
    await settle();
    assert.match(view.container.textContent ?? "", /2 dependencies added/);
    await click(button("Run")!);
    await settle();

    const selections = posted.map(({ path, body }) => [path, body.include_dependencies ?? false]);
    assert.deepEqual(selections, [
      ["/api/memory/tasks/estimate", false],
      ["/api/memory/tasks/estimate", true],
      ["/api/memory/tasks/run", true],
    ]);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("the task count includes tasks without an estimate, which still run", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  window.HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  const estimate = { ...EMPTY_ESTIMATE, task_count: 2, input_tokens: 2000, output_tokens_cap: 200, cost_usd: "0.02", equivalent_cost_usd: "0.02", unestimated: 1 };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const path = new URL(String(input)).pathname;
    const body = { "/api/memory/status": STATUS, "/api/memory/tasks/estimate": estimate, "/api/models": [], "/api/user/settings": SETTINGS }[path];
    assert.ok(body !== undefined, `unexpected request ${path}`);
    return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  }) as typeof fetch;

  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <MemoryStatusProvider server={SERVER}>
          <MemoryRunDialog server={SERVER} token="" selection={{ ids: [17, 18, 19] }} kinds={["session_extract"]} onClose={() => {}} onQueued={() => {}} />
        </MemoryStatusProvider>
      </NextIntlClientProvider>,
    );
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));
    const text = view.container.textContent ?? "";
    const runButton = Array.from(view.container.querySelectorAll("button")).find((element) => element.textContent?.trim() === "Run");

    assert.match(text, /Tasks3/);
    assert.match(text, /1 task has no estimate/);
    assert.equal(runButton?.disabled, false);

    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a subscription run costs nothing actual and shows its equivalent cost and both remaining budgets", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  window.HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  const status = { ...STATUS, day: { ...STATUS.day, spent_equivalent_cost_usd: "0.40", limit_equivalent_cost_usd: "1.00" } };
  const estimate = { ...EMPTY_ESTIMATE, task_count: 1, input_tokens: 9000, output_tokens_cap: 2000, equivalent_cost_usd: "0.09" };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const path = new URL(String(input)).pathname;
    const body = { "/api/memory/status": status, "/api/memory/tasks/estimate": estimate, "/api/models": [], "/api/user/settings": SETTINGS }[path];
    assert.ok(body !== undefined, `unexpected request ${path}`);
    return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  }) as typeof fetch;

  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <MemoryStatusProvider server={SERVER}>
          <MemoryRunDialog server={SERVER} token="" selection={{ ids: [17] }} kinds={["session_extract"]} onClose={() => {}} onQueued={() => {}} />
        </MemoryStatusProvider>
      </NextIntlClientProvider>,
    );
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));
    const text = view.container.textContent ?? "";

    assert.match(text, /~\$0\.00 \(≈ \$0\.09 equivalent\)/);
    assert.match(text, /\$1\.00 · ≈ \$0\.60 equivalent/);

    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

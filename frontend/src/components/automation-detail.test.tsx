import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import type { ReactNode } from "react";
import { AppRouterContext, type AppRouterInstance } from "next/dist/shared/lib/app-router-context.shared-runtime";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { automation, run } from "../../test/automation-fixtures";
import { click, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";
import type { Automation, AutomationRunNotice, SessionInfo } from "@/lib/types";
import type { AutomationRunListener } from "./app-shell-context";
import { AutomationDetail } from "./automation-detail";
import { LocaleProvider } from "./locale-provider";

const SERVER = "https://carapace.example.test";
const originalFetch = globalThis.fetch;

interface Request {
  method: string;
  path: string;
  body: unknown;
}

/** Answers the routes the page calls and records every request; PUT and POST echo the body with a summary. */
function fakeServer(runPages: Record<string, { items: ReturnType<typeof run>[]; next_cursor: string | null; has_more: boolean }> = {}) {
  const requests: Request[] = [];
  Object.defineProperty(globalThis, "fetch", {
    configurable: true,
    writable: true,
    value: async (input: string | URL | Request, init?: RequestInit) => {
      const url = new URL(String(input));
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      requests.push({ method, path: `${url.pathname}${url.search}`, body });
      if (url.pathname.endsWith("/runs")) {
        return Response.json(runPages[url.searchParams.get("cursor") ?? ""] ?? { items: [], next_cursor: null, has_more: false });
      }
      if (url.pathname.startsWith("/api/automations") && (method === "PUT" || method === "POST")) {
        return Response.json({ ...body, summary: automation().summary });
      }
      if (url.pathname === "/api/sessions") {
        const items = url.searchParams.get("owner") === "none"
          ? [session("chat-1", "Week planning"), session("chat-unattended", "Nightly", true)]
          : [session("run-1", "Morning run")];
        return Response.json({ items, has_more: false, next_cursor: null });
      }
      return Response.json([]);
    },
  });
  return requests;
}

function session(id: string, title: string, unattended = false): SessionInfo {
  return { session_id: id, title, visibility: "foreground", attributes: { archived: false, unattended } } as SessionInfo;
}

const router: AppRouterInstance = { push: () => {}, replace: () => {}, back: () => {}, forward: () => {}, refresh: () => {}, prefetch: () => {}, bfcacheId: "" };

function page(node: ReactNode) {
  return (
    <AppRouterContext.Provider value={router}>
      <LocaleProvider>
        <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
          {node}
        </NextIntlClientProvider>
      </LocaleProvider>
    </AppRouterContext.Provider>
  );
}

async function renderDetail(entry: Automation | null, saved: Automation[] = [], listeners: AutomationRunListener[] = []) {
  const view = await renderReact(
    page(
      <AutomationDetail
        server={SERVER}
        token="t"
        automation={entry}
        subscribeAutomationRuns={(listener) => {
          listeners.push(listener);
          return () => {};
        }}
        onSaved={(next) => void saved.push(next)}
        onDeleted={() => {}}
      />,
    ),
  );
  await runInAct(() => sleep(20));
  return view;
}

const button = (container: Element, label: string) =>
  Array.from(container.querySelectorAll("button")).find((entry) => entry.textContent?.trim() === label || entry.getAttribute("aria-label") === label)!;

test.afterEach(() => {
  Object.defineProperty(globalThis, "fetch", { configurable: true, writable: true, value: originalFetch });
});

test("a switch saves at once with what the server has, while a changed name waits for Save", async () => {
  const restore = installDom();
  const requests = fakeServer();
  try {
    const saved: Automation[] = [];
    const view = await renderDetail(automation(), saved);
    const name = view.container.querySelector<HTMLInputElement>('input[placeholder="Nightly inbox review"]')!;
    await setInputValue(name, "Evening digest");
    assert.ok(view.container.textContent!.includes("Unsaved changes"));
    assert.equal(requests.filter((request) => request.method === "PUT").length, 0);

    await click(button(view.container, "Include in memory"));
    await runInAct(() => sleep(10));
    const puts = requests.filter((request) => request.method === "PUT");
    assert.equal(puts.length, 1);
    assert.equal(puts[0].path, "/api/automations/digest");
    // The switch goes out on top of the saved definition: the half-typed name stays a draft.
    assert.deepEqual([(puts[0].body as Automation).name, (puts[0].body as Automation).memory_enabled], ["Daily digest", true]);
    assert.equal("summary" in (puts[0].body as object), false);
    assert.ok(view.container.textContent!.includes("Unsaved changes"));

    await click(button(view.container, "Save"));
    await runInAct(() => sleep(10));
    const save = requests.filter((request) => request.method === "PUT").at(-1)!;
    assert.deepEqual([(save.body as Automation).name, (save.body as Automation).memory_enabled], ["Evening digest", true]);
    assert.equal(saved.length, 2);
    await view.unmount();
  } finally {
    restore();
  }
});

test("delete sits in the page's menu, not next to Save", async () => {
  const restore = installDom();
  fakeServer();
  try {
    const view = await renderDetail(automation());
    assert.equal(button(view.container, "Delete"), undefined);
    await click(view.container.querySelector('button[aria-haspopup="menu"]')!);
    assert.ok(view.container.querySelector('[role="menuitem"]')!.textContent!.includes("Delete"));
    await view.unmount();
  } finally {
    restore();
  }
});

test("a new automation is all draft until its first save creates it", async () => {
  const restore = installDom();
  const requests = fakeServer();
  try {
    const saved: Automation[] = [];
    const view = await renderDetail(null, saved);
    await click(button(view.container, "Include in memory"));
    await setInputValue(view.container.querySelector<HTMLInputElement>('input[placeholder="Nightly inbox review"]')!, "Evening digest");
    await runInAct(async () => {
      const prompt = view.container.querySelector("textarea")!;
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")?.set?.call(prompt, "Wrap up the day.");
      prompt.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    assert.equal(requests.filter((request) => request.method !== "GET").length, 0);
    await click(button(view.container, "Create"));
    await runInAct(() => sleep(10));
    const post = requests.find((request) => request.method === "POST")!;
    assert.equal(post.path, "/api/automations");
    assert.deepEqual(
      [(post.body as Automation).id, (post.body as Automation).name, (post.body as Automation).memory_enabled],
      ["evening-digest", "Evening digest", true],
    );
    assert.equal(saved[0].id, "evening-digest");
    await view.unmount();
  } finally {
    restore();
  }
});

test("the persistent session offers unowned chats and the automation's own sessions, never unattended ones", async () => {
  const restore = installDom();
  const requests = fakeServer();
  try {
    const view = await renderDetail(automation({ unattended: false }));
    await click(button(view.container, "Persistent Session"));
    const options = Array.from(view.container.querySelectorAll("#automation-session-options option"), (option) => option.getAttribute("value"));
    assert.deepEqual(options, ["chat-1", "run-1"]);
    assert.ok(requests.some((request) => request.path === "/api/sessions?owner=none&limit=50"));
    // Persistent mode without a session is an unsaved choice, not a fresh-session automation.
    assert.ok(view.container.textContent!.includes("Unsaved changes"));
    await view.unmount();
  } finally {
    restore();
  }
});

test("the history pages through the runs and takes run notices in place", async () => {
  const restore = installDom();
  const requests = fakeServer({
    "": { items: [run("r3", "running", 5), run("r2", "ok", 60)], next_cursor: "c2", has_more: true },
    c2: { items: [run("r1", "failed", 1500)], next_cursor: null, has_more: false },
  });
  try {
    const listeners: AutomationRunListener[] = [];
    const view = await renderDetail(automation(), [], listeners);
    const rows = () => Array.from(view.container.querySelectorAll("tbody tr"), (row) => row.children[2].textContent);
    assert.deepEqual(rows(), ["running", "ok"]);

    await click(button(view.container, "Load more"));
    await runInAct(() => sleep(10));
    assert.deepEqual(rows(), ["running", "ok", "failed"]);
    assert.ok(requests.some((request) => request.path === "/api/automations/digest/runs?limit=20&cursor=c2"));
    assert.equal(button(view.container, "Load more"), undefined);

    const notice = (outcome: "ok" | "queued", id: string, automationId = "digest"): AutomationRunNotice => ({
      type: "automation_run",
      run: run(id, outcome, 0, automationId),
      summary: automation().summary,
    });
    await runInAct(() => {
      for (const listener of listeners) {
        listener.onRun(notice("ok", "r3"));
        listener.onRun(notice("queued", "r4"));
        listener.onRun(notice("queued", "x1", "other"));
      }
    });
    assert.deepEqual(rows(), ["queued", "ok", "ok", "failed"]);
    assert.equal(
      view.container.querySelector("tbody tr a")!.getAttribute("href"),
      "/?session=session-r4",
    );
    await view.unmount();
  } finally {
    restore();
  }
});

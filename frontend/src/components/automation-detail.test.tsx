import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import { useState, type ReactNode } from "react";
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
interface FakeServer extends Array<Request> {
  /** The next PUT answers 500. */
  failNextPut: boolean;
  /** Holds PUT answers until released, to look at the page while a save is in flight. */
  holdPuts: (() => void)[] | null;
}

function fakeServer(runPages: Record<string, { items: ReturnType<typeof run>[]; next_cursor: string | null; has_more: boolean }> = {}) {
  const requests = Object.assign([] as Request[], { failNextPut: false, holdPuts: null }) as FakeServer;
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
        if (method === "PUT" && requests.failNextPut) {
          requests.failNextPut = false;
          return new Response(null, { status: 500 });
        }
        if (method === "PUT" && requests.holdPuts) await new Promise<void>((release) => requests.holdPuts!.push(release));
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

/** The page as the Automations page holds it: what the server answers becomes the automation it shows. */
function Harness({ entry, saved, listeners }: { entry: Automation | null; saved: Automation[]; listeners: AutomationRunListener[] }) {
  const [current, setCurrent] = useState(entry);
  return (
    <AutomationDetail
      server={SERVER}
      token="t"
      automation={current}
      subscribeAutomationRuns={(listener) => {
        listeners.push(listener);
        return () => {};
      }}
      onSaved={(next) => {
        saved.push(next);
        if (current) setCurrent(next);
      }}
      onDeleted={() => {}}
    />
  );
}

async function renderDetail(entry: Automation | null, saved: Automation[] = [], listeners: AutomationRunListener[] = []) {
  const view = await renderReact(page(<Harness entry={entry} saved={saved} listeners={listeners} />));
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

const puts = (requests: Request[]) => requests.filter((request) => request.method === "PUT").map((request) => request.body as Automation);
const switchState = (container: Element, label: string) => button(container, label).getAttribute("aria-checked");

test("a failed instant save leaves the switch as the server has it, and Save after it sends the server's value", async () => {
  const restore = installDom();
  const requests = fakeServer();
  try {
    const view = await renderDetail(automation());
    requests.failNextPut = true;
    await click(button(view.container, "Include in memory"));
    await runInAct(() => sleep(10));
    assert.equal(switchState(view.container, "Include in memory"), "false");
    assert.ok(view.container.querySelector('[role="alert"]'));
    assert.ok(!view.container.textContent!.includes("Unsaved changes"));

    await setInputValue(view.container.querySelector<HTMLInputElement>('input[placeholder="Nightly inbox review"]')!, "Evening digest");
    await click(button(view.container, "Save"));
    await runInAct(() => sleep(10));
    assert.deepEqual([puts(requests).at(-1)!.name, puts(requests).at(-1)!.memory_enabled], ["Evening digest", false]);
    await view.unmount();
  } finally {
    restore();
  }
});

test("an unsaved session choice stays out of instant saves", async () => {
  const restore = installDom();
  const requests = fakeServer();
  try {
    const view = await renderDetail(automation({ unattended: false, private: true }));
    await click(button(view.container, "Persistent Session"));
    await click(button(view.container, "Include in memory"));
    await runInAct(() => sleep(10));
    // The switch goes out as the server has the automation: still a fresh session per run, still private.
    assert.deepEqual([puts(requests)[0].persistent_session_id, puts(requests)[0].private, puts(requests)[0].memory_enabled], [null, true, true]);
    // The fresh-session options still show what is saved, and the session choice is still unsaved.
    assert.equal(switchState(view.container, "Private"), "true");
    assert.ok(view.container.textContent!.includes("Unsaved changes"));

    await setInputValue(view.container.querySelector<HTMLInputElement>('input[list="automation-session-options"]')!, "chat-1");
    await click(button(view.container, "Save"));
    await runInAct(() => sleep(10));
    // Saving the persistent session clears the options it keeps for itself.
    assert.deepEqual([puts(requests).at(-1)!.persistent_session_id, puts(requests).at(-1)!.private], ["chat-1", false]);
    await view.unmount();
  } finally {
    restore();
  }
});

test("the icon field takes one emoji the server accepts, and waits while another save is in flight", async () => {
  const restore = installDom();
  const requests = fakeServer();
  try {
    const view = await renderDetail(automation());
    const icon = () => view.container.querySelector<HTMLInputElement>('input[placeholder="📬"]')!;
    await setInputValue(icon(), "©");
    await setInputValue(icon(), "ab");
    assert.equal(puts(requests).length, 0, "a text symbol or letters are no icon");
    await setInputValue(icon(), "1️⃣");
    await runInAct(() => sleep(10));
    assert.equal(puts(requests).at(-1)!.icon, "1️⃣");

    requests.holdPuts = [];
    await click(button(view.container, "Include in memory"));
    assert.equal(icon().disabled, true);
    for (const release of requests.holdPuts) release();
    requests.holdPuts = null;
    await runInAct(() => sleep(10));
    assert.equal(icon().disabled, false);
    await view.unmount();
  } finally {
    restore();
  }
});

test("a run shows how long it waited in the queue and links its turn's timeline", async () => {
  const restore = installDom();
  const waited = { ...run("r2", "ok", 60), started_at: "2026-12-06T11:03:00.000Z", ended_at: "2026-12-06T11:04:12.000Z" };
  const queued = run("r3", "queued", 1);
  fakeServer({ "": { items: [queued, waited, run("r1", "ok", 120)], next_cursor: null, has_more: false } });
  try {
    const view = await renderDetail(automation());
    const rows = Array.from(view.container.querySelectorAll("tbody tr"));
    assert.equal(rows[1].children[3].textContent, "1 min 12 swaited 3 min 0 s");
    // A start a second after the trigger is no wait worth showing.
    assert.equal(rows[2].children[3].textContent, "1 min 11 s");
    assert.match(rows[1].children[0].getAttribute("title")!, /\nstarted /);
    assert.equal(rows[1].querySelector('a[aria-label="The run\'s turn in the debug timeline"]')!.getAttribute("href"), "/?session=session-r2&view=debug&tab=timeline&turn=turn-r2");
    // A queued run has no turn yet, so only its session.
    assert.deepEqual(Array.from(rows[0].querySelectorAll("a"), (link) => link.textContent), ["Open session"]);
    await view.unmount();
  } finally {
    restore();
  }
});

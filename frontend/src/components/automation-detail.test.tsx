import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import { useState, type ReactNode } from "react";
import { AppRouterContext, type AppRouterInstance } from "next/dist/shared/lib/app-router-context.shared-runtime";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { automation, run } from "../../test/automation-fixtures";
import { effectiveDefaults } from "../../test/default-models";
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

/** The user settings with the platform's default models and the user's *own*. */
function defaultModels(own: { agent?: string }) {
  return {
    server_defaults: { models: {}, budget: {}, memory_prompt_budget_tokens: 4000 },
    effective_default_models: effectiveDefaults(own),
    available_models: [],
    settings: { timezone: "UTC", default_models: own, memory: { auto_mode: false, budget: {}, prompt_budget_tokens: null } },
  };
}

function fakeServer(runPages: Record<string, { items: ReturnType<typeof run>[]; next_cursor: string | null; has_more: boolean }> = {}, own: { agent?: string } = {}) {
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
        if (body.persistent_session_id === "@new") {
          return Response.json({ ...body, persistent_session_id: "created-chat", summary: automation().summary });
        }
        return Response.json({ ...body, summary: automation().summary });
      }
      if (url.pathname === "/api/user/settings") return Response.json(defaultModels(own));
      if (url.pathname === "/api/knowledge/skills") {
        return Response.json({ skills: [{ name: "mail", icon: "📬" }, { name: "weather", icon: null }] });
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

test("a role without a model names the user's own default, or else the platform's", async () => {
  const restore = installDom();
  fakeServer({}, { agent: "anthropic:own" });
  try {
    const view = await renderDetail(automation());
    const pickers = Array.from(view.container.querySelectorAll("button[aria-haspopup=listbox]")).map((picker) => picker.textContent);
    assert.deepEqual(pickers, ["Defaultanthropic:own", "Platform defaultanthropic:guard", "Platform defaultanthropic:title"]);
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
    await click(button(view.container, "More actions"));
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
    // Limited from the start: declared credentials only, no knowledge pushes.
    assert.deepEqual([(post.body as Automation).skills, (post.body as Automation).credentials, (post.body as Automation).knowledge_push], [null, { extra: [] }, false]);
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
    await click(button(view.container, "Persistent session"));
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

test("creating a persistent session waits for Save and later saves reuse the returned chat", async () => {
  const restore = installDom();
  const requests = fakeServer();
  try {
    const view = await renderDetail(automation({ unattended: false, start_in_background: true }));
    await click(button(view.container, "Persistent session"));
    await click(button(view.container, "Create on save"));
    assert.equal(view.container.querySelector('input[list="automation-session-options"]'), null);
    assert.equal(puts(requests).length, 0);
    await click(button(view.container, "Enabled"));
    assert.equal(puts(requests)[0].persistent_session_id, null);
    await click(button(view.container, "Save"));
    const save = puts(requests)[1];
    assert.deepEqual([save.persistent_session_id, save.start_in_background], ["@new", false]);
    const input = view.container.querySelector<HTMLInputElement>('input[list="automation-session-options"]')!;
    assert.equal(input.value, "created-chat");
    await setInputValue(view.container.querySelector<HTMLInputElement>('input[placeholder="Nightly inbox review"]')!, "Evening digest");
    await click(button(view.container, "Save"));
    assert.equal(puts(requests)[2].persistent_session_id, "created-chat");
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
    const rows = () => Array.from(view.container.querySelectorAll("li [role=img]"), (icon) => icon.getAttribute("aria-label"));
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
    assert.equal(view.container.querySelector("li a")!.getAttribute("href"), "/?session=session-r4");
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
    await click(button(view.container, "Persistent session"));
    // The new-session options go with the choice, though it is not saved yet.
    assert.equal(button(view.container, "Private"), undefined);
    await click(button(view.container, "Enabled"));
    await runInAct(() => sleep(10));
    // The switch goes out as the server has the automation: still a fresh session per run, still private.
    assert.deepEqual([puts(requests)[0].persistent_session_id, puts(requests)[0].private, puts(requests)[0].enabled], [null, true, false]);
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

test("the icon button opens a field that takes one emoji the server accepts, and waits while another save is in flight", async () => {
  const restore = installDom();
  const requests = fakeServer();
  try {
    const view = await renderDetail(automation());
    await click(button(view.container, "Change icon"));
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

/** The rows of the run history: line 1, line 2 and the outcome. */
const runRows = (container: Element) =>
  Array.from(container.querySelectorAll("li"), (row) => [
    row.querySelector("a")!.textContent,
    row.querySelector("p")!.textContent,
    row.querySelector("[role=img]")!.getAttribute("aria-label"),
  ]);

test("a run row shows its session's title without the emoji, how it ran and links its turn's timeline", async () => {
  const restore = installDom();
  const waited = { ...run("r2", "ok", 60), session_title: "📰 Briefing for Monday", started_at: "2026-12-06T11:03:00.000Z", ended_at: "2026-12-06T11:04:12.000Z" };
  const queued = run("r3", "queued", 1);
  fakeServer({ "": { items: [queued, waited, run("r1", "failed", 120)], next_cursor: null, has_more: false } });
  try {
    const listeners: AutomationRunListener[] = [];
    const view = await renderDetail(automation(), [], listeners);
    // An untitled session shows the automation's name; a start a second after the trigger is no wait worth showing.
    assert.deepEqual(runRows(view.container).map(([title, facts, outcome]) => [title, facts!.replace(/^Schedule · [^·]+?(?= ·|$)/, "Schedule · <time>"), outcome]), [
      ["Daily digest", "Schedule · <time>", "queued"],
      ["Briefing for Monday", "Schedule · <time> · 1 min 12 s · waited 3 min 0 s · $0.01", "ok"],
      ["Daily digest", "Schedule · <time> · 1 min 11 s · $0.01", "failed"],
    ]);
    const rows = Array.from(view.container.querySelectorAll("li"));
    assert.ok(rows[1].querySelector("[aria-hidden=true]")!.innerHTML.includes("1f4f0"), "the emoji stands in its column");
    assert.equal(rows[1].querySelector('a[aria-label="The run\'s turn in the debug timeline"]')!.getAttribute("href"), "/?session=session-r2&view=debug&tab=timeline&turn=turn-r2");
    // A queued run has no turn yet, so only its session.
    assert.deepEqual(Array.from(rows[0].querySelectorAll("a"), (link) => link.getAttribute("href")), ["/?session=session-r3"]);

    // The title comes after the turn: a session change carries it to the row.
    await runInAct(() => {
      for (const listener of listeners) listener.onSession?.({ ...session("session-r3", "📬 Inbox sorted") });
    });
    assert.equal(runRows(view.container)[0][0], "Inbox sorted");
    await view.unmount();
  } finally {
    restore();
  }
});

test("a persistent session's runs lead with their time, without a title or emoji column", async () => {
  const restore = installDom();
  const inChat = { ...run("r2", "ok", 60), session_id: "chat-1", session_title: "📅 Week planning" };
  // From before the switch to the persistent session: a session of its own, shown as one.
  const before = { ...run("r1", "ok", 600), session_title: "📬 Mail sorted" };
  fakeServer({ "": { items: [inChat, before], next_cursor: null, has_more: false } });
  try {
    const view = await renderDetail(automation({ unattended: false, persistent_session_id: "chat-1" }));
    const [persistentRow, ownRow] = runRows(view.container);
    assert.deepEqual(persistentRow.slice(1), ["Schedule · 1 min 11 s · $0.01", "ok"]);
    assert.ok(view.container.querySelector("li a span[title]"), "the time leads, its exact value in the tooltip");
    assert.equal(ownRow[0], "Mail sorted");
    const rows = view.container.querySelectorAll("li");
    assert.equal(rows[0].querySelector(":scope > [aria-hidden=true]"), null);
    assert.ok(rows[1].querySelector(":scope > [aria-hidden=true]"));
    // The session keeps its own model and modes; the memory switches still apply to the automation's own sessions.
    assert.equal(button(view.container, "Private"), undefined);
    assert.ok(button(view.container, "Include in memory"));
    await view.unmount();
  } finally {
    restore();
  }
});

test("the prompt reads as markdown until it is edited, and an empty one starts in the editor", async () => {
  const restore = installDom();
  fakeServer();
  try {
    const view = await renderDetail(automation({ prompt: "Read [the forecast](https://weather.example/today)." }));
    assert.equal(view.container.querySelector("textarea"), null);
    // A link stays a link.
    await click(view.container.querySelector('a[href="https://weather.example/today"]')!);
    assert.equal(view.container.querySelector("textarea"), null);

    await click(view.container.querySelector("a[href^='https://weather']")!.closest(".prose")!);
    const editor = view.container.querySelector("textarea")!;
    assert.equal(editor.value, "Read [the forecast](https://weather.example/today).");
    await runInAct(() => {
      editor.dispatchEvent(new window.FocusEvent("focusout", { bubbles: true }));
    });
    assert.equal(view.container.querySelector("textarea"), null);
    await view.unmount();

    const fresh = await renderDetail(null);
    const empty = fresh.container.querySelector("textarea")!;
    assert.ok(empty, "a new automation starts in the editor");
    // Typing the first character keeps the editor.
    await runInAct(() => empty.focus());
    await runInAct(() => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")?.set?.call(empty, "W");
      empty.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    assert.equal(fresh.container.querySelector("textarea"), empty);
    await fresh.unmount();
  } finally {
    restore();
  }
});

test("run with input asks for the input in a dialog and sends it with the run", async () => {
  const restore = installDom();
  window.HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  const requests = fakeServer();
  try {
    const view = await renderDetail(automation());
    await click(button(view.container, "More ways to run"));
    await click(button(view.container, "Run with input…"));
    const input = view.container.querySelector<HTMLTextAreaElement>("dialog textarea")!;
    await runInAct(() => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")?.set?.call(input, "Skip the calendar today.");
      input.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    await runInAct(() => {
      view.container.querySelector("dialog form")!.dispatchEvent(new window.Event("submit", { bubbles: true, cancelable: true }));
    });
    await runInAct(() => sleep(10));
    const sent = requests.find((request) => request.path === "/api/automations/digest/run")!;
    assert.equal((sent.body as { data: string }).data, "Skip the calendar today.");
    await view.unmount();
  } finally {
    restore();
  }
});

const lastPut = (requests: FakeServer) => requests.filter((request) => request.method === "PUT").at(-1)!.body as Automation;

test("the access block saves each control at once and shows which vault paths count as declared", async () => {
  const restore = installDom();
  const requests = fakeServer();
  try {
    const access = { declared: [{ vault_path: "mail/imap", skill: "mail", slot: "imap" }], missing_skills: [], disabled_skills: [] };
    const view = await renderDetail(automation({ access }));
    assert.ok(view.container.textContent!.includes("mail/imapmail · imap"));

    await click(button(view.container, "Only these"));
    await runInAct(() => sleep(10));
    assert.deepEqual(lastPut(requests).skills, []);
    assert.ok(view.container.textContent!.includes("None picked: the agent sees no skill."));

    await click(view.container.querySelector<HTMLButtonElement>('[aria-label="Allowed skills"] button[aria-pressed="false"]')!);
    await runInAct(() => sleep(10));
    assert.deepEqual(lastPut(requests).skills, ["mail"]);

    await click(button(view.container, "Declared credentials only"));
    await runInAct(() => sleep(10));
    assert.deepEqual(lastPut(requests).credentials, { extra: [] });

    await click(button(view.container, "May push to the knowledge repo"));
    await runInAct(() => sleep(10));
    assert.equal(lastPut(requests).knowledge_push, false);
    await view.unmount();
  } finally {
    restore();
  }
});

test("a listed skill the repo lacks stays, marked missing, and an extra path can be removed", async () => {
  const restore = installDom();
  const requests = fakeServer();
  try {
    const view = await renderDetail(automation({
      skills: ["mail", "ghost"],
      credentials: { extra: ["shop/api"] },
      access: { declared: [], missing_skills: ["ghost"], disabled_skills: [] },
    }));
    const pills = Array.from(view.container.querySelectorAll('[aria-label="Allowed skills"] button'), (pill) => pill.textContent);
    assert.deepEqual(pills, ["📬mail", "weather", "ghostmissing"]);

    await click(button(view.container, "Remove shop/api"));
    await runInAct(() => sleep(10));
    assert.deepEqual(lastPut(requests).credentials, { extra: [] });
    await view.unmount();
  } finally {
    restore();
  }
});

test("with a persistent session the access block is disabled and says why", async () => {
  const restore = installDom();
  fakeServer();
  try {
    const view = await renderDetail(automation({ persistent_session_id: "chat-1", unattended: false, skills: ["mail"], credentials: { extra: [] } }));
    const block = Array.from(view.container.querySelectorAll("section")).find((section) => section.querySelector("h3")?.textContent === "Access")!;
    assert.ok(block.textContent!.includes("only to sessions the automation creates"));
    assert.deepEqual(Array.from(block.querySelectorAll("button, input"), (control) => (control as HTMLButtonElement).disabled).filter((on) => !on), []);
    await view.unmount();
  } finally {
    restore();
  }
});

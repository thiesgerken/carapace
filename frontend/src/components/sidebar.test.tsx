import assert from "node:assert/strict";
import test from "node:test";
import { PathnameContext } from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { NextIntlClientProvider } from "next-intl";

import german from "../../messages/de.json";
import english from "../../messages/en.json";
import { click, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";
import type { BackgroundSessions } from "@/hooks/use-background-sessions";
import { saveSessionEmojiStyle } from "@/lib/storage";
import type { SessionInfo } from "@/lib/types";
import { LocaleProvider } from "./locale-provider";
import { Sidebar } from "./sidebar";

const lastActive = new Date().toISOString();
const session: SessionInfo = {
  session_id: "demo-1",
  origin: "user",
  owner: null,
  visibility: "foreground",
  foreground_reason: null,
  foreground_cause: null,
  created_at: "2026-11-26T08:00:00Z",
  last_active: lastActive,
  knowledge_last_committed_at: lastActive,
  title: "Plan the garden",
  attributes: { private: false, archived: false, pinned: true, favorite: false, unattended: false, ask_mode: false, yolo_mode: false },
  budget: {},
  activated_rules: [],
  disabled_rules: [],
  message_count: 3,
  sandbox: { exists: true, status: "running", storage_present: true, last_measured_used_bytes: 77 * 1024 * 1024 },
  status: { needs_you: false, running: false, unread: false, failed: false },
};

/** A row's text column: its title line, then its meta line (the emoji column stands before it). */
const textLines = (row: Element) => Array.from(row.children[0].children[1].children);

/** What a row's emoji column shows: the emoji's alt text, or "" for the empty slot. */
const emojiSlot = (row: Element) => row.children[0].children[0].querySelector("img")?.alt ?? row.children[0].children[0].textContent;

const menuItem = (row: Element, label: string) =>
  Array.from(row.querySelectorAll('[role="menuitem"]')).find((item) => item.textContent === label)!;

const noBackground: BackgroundSessions = {
  summaries: [],
  reveal: new Map(),
  showMore: () => {},
  hide: () => {},
  showAll: () => {},
  hideAll: () => {},
  noteSession: () => {},
  refresh: () => {},
};

test("a session that belongs to an automation shows the automation's name on its meta line, as a link to it", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  try {
    const owned: SessionInfo = { ...session, owner: { kind: "automation", id: "digest", name: "Daily digest", icon: null } };
    const calls: string[] = [];
    const view = await renderReact(
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={[owned]}
              activeSessionId={null}
              onSelect={(id) => void calls.push(`select ${id}`)}
              onNew={() => {}}
              onNavigate={() => void calls.push("navigate")}
              onUpdateAttributes={async () => owned}
              background={noBackground}
              onMoveSession={async () => session}
              onOpenAutomation={(id) => void calls.push(`open ${id}`)}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>,
    );
    const row = view.container.querySelector('[role="button"][aria-pressed]')!;
    const [, metaLine] = textLines(row);
    assert.equal(metaLine.textContent, "just nowDaily digest");
    // The badge opens its automation, and its click stays out of the row.
    const badge = metaLine.querySelector<HTMLButtonElement>('button[aria-label="Open automation Daily digest"]')!;
    await click(badge);
    assert.deepEqual(calls, ["navigate", "open digest"]);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a title's leading emoji stands in its own column, and a row without one keeps the slot empty", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  try {
    const titled: SessionInfo[] = [
      { ...session, session_id: "taxes", title: "🧾 Sort the tax papers" },
      { ...session, session_id: "plain", title: "Plan the garden" },
      { ...session, session_id: "later", title: "Taxes 🧾 sorted" },
    ];
    const view = await renderReact(
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={titled}
              activeSessionId={null}
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => session}
              background={noBackground}
              onMoveSession={async () => session}
              onOpenAutomation={() => {}}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>,
    );
    const rows = Array.from(view.container.querySelectorAll('[role="button"][aria-pressed]'));
    assert.deepEqual(rows.map(emojiSlot), ["🧾", "", ""]);
    const titles = rows.map((row) => row.querySelector(".truncate")!);
    // Emoji render as images: read them by their alt text.
    const shown = (title: Element) =>
      Array.from(title.querySelectorAll("span > *")).map((node) => (node.tagName === "IMG" ? node.getAttribute("alt") : node.textContent)).join("");
    assert.deepEqual(titles.map(shown), ["Sort the tax papers", "Plan the garden", "Taxes 🧾 sorted"]);
    // The full title stays the row's tooltip.
    assert.equal(titles[0].getAttribute("title"), "🧾 Sort the tax papers");
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("monochrome session emoji draw with the automation icon's font, coloured ones as images", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  try {
    const titled: SessionInfo[] = [{ ...session, session_id: "taxes", title: "❤️ Sort the tax papers" }];
    const view = await renderReact(
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={titled}
              activeSessionId={null}
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => session}
              background={noBackground}
              onMoveSession={async () => session}
              onOpenAutomation={() => {}}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>,
    );
    const slot = () => view.container.querySelector('[role="button"][aria-pressed]')!.children[0].children[0];
    assert.equal(slot().querySelector("img")?.getAttribute("alt"), "❤️", "coloured by default");

    await runInAct(() => saveSessionEmojiStyle("mono"));
    const mono = slot().querySelector<HTMLElement>("span[style]")!;
    assert.equal(slot().querySelector("img"), null);
    assert.match(mono.getAttribute("style") ?? "", /Noto Emoji/);
    assert.equal(mono.textContent, "❤", "without its variation selector, which would ask for the colour font");

    await runInAct(() => saveSessionEmojiStyle("color"));
    assert.ok(slot().querySelector("img"));
    await view.unmount();
  } finally {
    localStorage.removeItem("carapace_session_emoji_style");
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a session row is a title and one meta line, with its actions behind a ⋯ menu that never opens the row", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  try {
    const calls: string[] = [];
    const view = await renderReact(
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={[session]}
              activeSessionId={null}
              onSelect={(id) => calls.push(`select ${id}`)}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async (id, attributes) => {
                calls.push(`update ${id} ${JSON.stringify(attributes)}`);
                return session;
              }}
              background={noBackground}
              onMoveSession={async () => session}
              onOpenAutomation={() => {}}
              onSetArchived={async (id, archived) => void calls.push(`archived ${id} ${archived}`)}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>,
    );
    const row = view.container.querySelector('[role="button"][aria-pressed]')!;
    const [titleLine, metaLine] = textLines(row);
    assert.equal(titleLine.textContent, "Plan the gardenPinned session");
    // Channel, knowledge state, sandbox and message count are left to the session header.
    assert.equal(metaLine.textContent, "just now");

    const trigger = row.querySelector('button[aria-haspopup="menu"]')!;
    await runInAct(() => {
      trigger.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    await click(trigger);
    const archive = Array.from(row.querySelectorAll('[role="menuitem"]')).find((item) => item.textContent === "Archive")!;
    await click(archive);
    assert.deepEqual(calls, ["archived demo-1 true"]);

    await click(titleLine);
    assert.deepEqual(calls, ["archived demo-1 true", "select demo-1"]);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("the header's magnifier opens the search row focused; Escape or its X closes it and clears the query", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify([]))) as typeof fetch;
  try {
    const view = await renderReact(
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={[session]}
              activeSessionId={null}
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => session}
              background={noBackground}
              onMoveSession={async () => session}
              onOpenAutomation={() => {}}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>,
    );
    const input = () => view.container.querySelector<HTMLInputElement>('input[aria-label="Search sessions"]');
    const toggle = view.container.querySelector('button[aria-label="Search sessions"]')!;
    assert.equal(input(), null);
    assert.equal(toggle.getAttribute("aria-expanded"), "false");

    await click(toggle);
    assert.equal(document.activeElement, input());
    assert.equal(toggle.getAttribute("aria-expanded"), "true");
    assert.ok(view.container.querySelector('[role="radiogroup"][aria-label="Search in"]'));

    await setInputValue(input()!, "garden");
    await runInAct(() => {
      input()!.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    assert.equal(input(), null);
    // The focused input is gone, so focus returns to the magnifier instead of falling to the page.
    assert.equal(document.activeElement, toggle);

    // Reopened, the query starts empty; the X closes the row too.
    await click(toggle);
    assert.equal(input()!.value, "");
    await setInputValue(input()!, "garden");
    await click(view.container.querySelector('button[aria-label="Close search"]')!);
    assert.equal(input(), null);
    assert.equal(document.activeElement, toggle);
    await click(toggle);
    assert.equal(input()!.value, "");
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a row shows one icon for its most pressing state: needs you, then running, then unread", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  const withStatus = (id: string, status: Partial<SessionInfo["status"]>): SessionInfo => ({
    ...session,
    session_id: id,
    title: id,
    attributes: { ...session.attributes, pinned: false },
    status: { ...session.status, ...status },
  });
  try {
    const view = await renderReact(
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={[
                withStatus("waiting", { needs_you: true, running: true, unread: true }),
                withStatus("busy", { running: true, unread: true }),
                withStatus("answered", { unread: true }),
                withStatus("quiet", {}),
              ]}
              activeSessionId={null}
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => session}
              background={noBackground}
              onMoveSession={async () => session}
              onOpenAutomation={() => {}}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>,
    );
    const titleLines = Array.from(view.container.querySelectorAll('[role="button"][aria-pressed]'))
      .map((row) => textLines(row)[0].textContent);
    assert.deepEqual(titleLines, ["waitingNeeds you", "busyRunning", "answeredNew reply", "quiet"]);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("automation groups sit above the chats, background sessions hide behind hints that reveal them greyed", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  try {
    const mail = { kind: "automation" as const, id: "mail", name: "Mail triage", icon: null };
    const chat: SessionInfo = { ...session, session_id: "chat", title: "Plan the garden", attributes: { ...session.attributes, pinned: false } };
    const inbox: SessionInfo = { ...chat, session_id: "inbox", title: "Inbox watch", owner: mail };
    const older: SessionInfo = {
      ...inbox,
      session_id: "older",
      title: "Order printer toner",
      visibility: "background",
      last_active: new Date(Date.now() - 3_600_000).toISOString(),
    };
    const calls: string[] = [];
    const background = (revealed: boolean): BackgroundSessions => ({
      ...noBackground,
      summaries: [
        { owner: mail, count: 9, running: true, failed: false },
        { owner: null, count: 2, running: false, failed: false },
      ],
      reveal: revealed ? new Map([["automation:mail", [older]]]) : new Map(),
      showMore: (key) => void calls.push(`more ${key}`),
      hide: (key) => void calls.push(`hide ${key}`),
      showAll: (keys) => void calls.push(`all ${keys.join(",")}`),
    });
    const render = (revealed: boolean) => (
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={[inbox, chat]}
              activeSessionId={null}
              onSelect={(id) => void calls.push(`select ${id}`)}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => chat}
              background={background(revealed)}
              onMoveSession={async (id, visibility) => {
                calls.push(`move ${id} ${visibility}`);
                return chat;
              }}
              onOpenAutomation={(id) => void calls.push(`open ${id}`)}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>
    );
    const view = await renderReact(render(false));
    const text = view.container.textContent!;
    // The group heading is the badge, so its row has none; the chats follow in their date group.
    assert.ok(text.indexOf("Mail triage") < text.indexOf("Inbox watch"));
    assert.ok(text.indexOf("Inbox watch") < text.indexOf("Today"));
    assert.ok(text.includes("+9 background sessions"));
    assert.ok(text.includes("running"));
    assert.ok(text.includes("+2 background chats"));
    assert.ok(text.includes("11 background sessions hidden"));
    assert.equal(view.container.querySelectorAll('[role="button"][aria-pressed]')[0].textContent!.includes("Mail triage"), false);

    const button = (label: string) => Array.from(view.container.querySelectorAll("button")).find((entry) => entry.textContent === label)!;
    await click(button("+9 background sessions"));
    await click(button("Show all"));
    const inboxRow = view.container.querySelectorAll('[role="button"][aria-pressed]')[0];
    await click(inboxRow.querySelector('button[aria-haspopup="menu"]')!);
    await click(menuItem(inboxRow, "Move to background"));
    assert.deepEqual(calls, ["more automation:mail", "all automation:mail,chats", "move inbox background"]);

    await view.rerender(render(true));
    const revealedRow = Array.from(view.container.querySelectorAll('[role="button"][aria-pressed]')).find((row) => row.textContent!.includes("Order printer toner"))!;
    assert.ok(revealedRow.querySelector(".text-muted-foreground")!.textContent!.includes("Order printer toner"));
    assert.ok(revealedRow.querySelector('[title="Background session"]'));
    assert.ok(button("Hide background sessions"));
    assert.ok(button("8 more"));
    await click(revealedRow.querySelector('button[aria-haspopup="menu"]')!);
    await click(menuItem(revealedRow, "Bring to foreground"));
    assert.equal(calls.at(-1), "move older foreground");
    await click(view.container.querySelector('button[aria-label="Open automation Mail triage"]')!);
    assert.equal(calls.at(-1), "open mail");

    // Archived rows offer no move: their section ignores foreground and background.
    const archived: SessionInfo = { ...chat, session_id: "archived", title: "Old plan", attributes: { ...chat.attributes, archived: true } };
    await view.rerender(
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={[archived]}
              showArchivedSessions
              activeSessionId={null}
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => archived}
              background={noBackground}
              onMoveSession={async () => archived}
              onOpenAutomation={() => {}}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>,
    );
    const archivedRow = view.container.querySelector('[role="button"][aria-pressed]')!;
    assert.ok(archivedRow.textContent!.includes("Old plan"));
    await click(archivedRow.querySelector('button[aria-haspopup="menu"]')!);
    assert.deepEqual(Array.from(archivedRow.querySelectorAll('[role="menuitem"]'), (item) => item.textContent), ["Pin", "Favorite", "Unarchive", "Delete"]);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a session whose latest turn failed shows the failure marker until it is read", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  try {
    const failed: SessionInfo = { ...session, status: { needs_you: false, running: false, unread: true, failed: true } };
    const view = await renderReact(
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={[failed]}
              activeSessionId={null}
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => failed}
              background={noBackground}
              onMoveSession={async () => failed}
              onOpenAutomation={() => {}}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>,
    );
    const row = view.container.querySelector('[role="button"][aria-pressed]')!;
    // Failed outranks unread: the row shows the one, not the other.
    assert.ok(row.querySelector(`[title="${english.sidebar.status.failed}"]`));
    assert.equal(row.querySelector(`[title="${english.sidebar.status.unread}"]`), null);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a session brought forward shows why under the title: the agent's reason or carapace's cause", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  try {
    const failed: SessionInfo = { ...session, foreground_reason: "The plumber's invoice needs your approval" };
    const view = await renderReact(
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={[failed]}
              activeSessionId={null}
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => failed}
              background={noBackground}
              onMoveSession={async () => failed}
              onOpenAutomation={() => {}}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>,
    );
    const row = view.container.querySelector('[role="button"][aria-pressed]')!;
    assert.ok(row.textContent!.includes("The plumber's invoice needs your approval"));

    // carapace's own move gives a cause, which the client words.
    const approval: SessionInfo = { ...failed, foreground_reason: null, foreground_cause: "needs_approval" };
    await view.rerender(
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={[approval]}
              activeSessionId={null}
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => approval}
              background={noBackground}
              onMoveSession={async () => approval}
              onOpenAutomation={() => {}}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>,
    );
    assert.ok(view.container.querySelector('[role="button"][aria-pressed]')!.textContent!.includes(english.visibilityCause.needs_approval));
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("the background footer says how many sessions are hidden or shown and offers only actions that change something", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  try {
    const mail = { kind: "automation" as const, id: "mail", name: "Mail triage", icon: null };
    const chat: SessionInfo = { ...session, session_id: "chat", attributes: { ...session.attributes, pinned: false } };
    const inbox: SessionInfo = { ...chat, session_id: "inbox", title: "Inbox watch", owner: mail };
    const page = (owner: SessionInfo["owner"], ...ids: string[]) =>
      ids.map((id): SessionInfo => ({ ...chat, session_id: id, title: id, owner, visibility: "background" }));
    const render = (summaries: BackgroundSessions["summaries"], reveal: BackgroundSessions["reveal"], messages = english) => (
      <PathnameContext.Provider value="/">
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={[inbox, chat]}
              activeSessionId={null}
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => chat}
              background={{ ...noBackground, summaries, reveal }}
              onMoveSession={async () => chat}
              onOpenAutomation={() => {}}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>
    );
    const summaries = [
      { owner: mail, count: 3, running: false, failed: false },
      { owner: null, count: 1, running: false, failed: false },
    ];
    const view = await renderReact(render(summaries, new Map()));
    const footer = () => {
      const buttons = Array.from(view.container.querySelectorAll("button"), (button) => button.textContent);
      const text = view.container.textContent!;
      return {
        claim: /\d+( of \d+)? background sessions? (hidden|shown)|\d+ Hintergrund-Sessions? (aus|ein)geblendet/.exec(text)?.[0],
        actions: buttons.filter((label) => ["Show all", "Hide all", "Alle zeigen", "Alle ausblenden"].includes(label!)),
      };
    };

    assert.deepEqual(footer(), { claim: "4 background sessions hidden", actions: ["Show all"] });

    // One group partly revealed, the chats not at all.
    await view.rerender(render(summaries, new Map([["automation:mail", page(mail, "a")]])));
    assert.deepEqual(footer(), { claim: "3 of 4 background sessions hidden", actions: ["Show all", "Hide all"] });

    // Every group revealed, but the mail group has a page left to load: its "more" link loads it, not "Show all".
    await view.rerender(render(summaries, new Map([["automation:mail", page(mail, "a")], ["chats", page(null, "c")]])));
    assert.deepEqual(footer(), { claim: "2 of 4 background sessions hidden", actions: ["Hide all"] });

    await view.rerender(render(summaries, new Map([["automation:mail", page(mail, "a", "b", "d")], ["chats", page(null, "c")]])));
    assert.deepEqual(footer(), { claim: "4 background sessions shown", actions: ["Hide all"] });
    // Nothing hidden: the open eye, not the crossed-out one.
    const footerLine = Array.from(view.container.querySelectorAll("span")).find((span) => span.textContent === "4 background sessions shown")!.parentElement!;
    assert.deepEqual(Array.from(footerLine.querySelectorAll("svg"), (icon) => icon.getAttribute("class")?.includes("lucide-eye-off")), [false]);

    const one = [{ owner: mail, count: 1, running: false, failed: false }];
    await view.rerender(render(one, new Map([["automation:mail", page(mail, "a")]]), german));
    assert.deepEqual(footer(), { claim: "1 Hintergrund-Session eingeblendet", actions: ["Alle ausblenden"] });
    await view.rerender(render(one, new Map(), german));
    assert.deepEqual(footer(), { claim: "1 Hintergrund-Session ausgeblendet", actions: ["Alle zeigen"] });
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("pages other than the chat show the app's sections instead of the sessions", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  try {
    const renderAt = (pathname: string) => renderReact(
      <PathnameContext.Provider value={pathname}>
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Sidebar
              server=""
              token="demo"
              isAdmin={false}
              sessions={[session]}
              activeSessionId={null}
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => session}
              background={noBackground}
              onMoveSession={async () => session}
              onOpenAutomation={() => {}}
              onSetArchived={async () => {}}
              archivingSessionIds={[]}
              onDelete={async () => {}}
              onDisconnect={() => {}}
              githubUrl="https://github.com/thiesgerken/carapace"
            />
          </NextIntlClientProvider>
        </LocaleProvider>
      </PathnameContext.Provider>,
    );

    const settings = await renderAt("/settings/models");
    const nav = settings.container.querySelector('nav[aria-label="Sections"]')!;
    assert.deepEqual(
      Array.from(nav.querySelectorAll("a"), (link) => [link.getAttribute("href"), link.textContent, link.getAttribute("aria-current")]),
      [
        ["/", "Back to chats", null],
        ["/knowledge", "Knowledge", null],
        ["/skills", "Skills", null],
        ["/memory", "Memory", null],
        ["/automations", "Automations", null],
        ["/settings", "Settings", "page"],
      ],
    );
    assert.equal(settings.container.querySelector("[aria-pressed]"), null);
    assert.equal(settings.container.querySelector('button[aria-label="Search sessions"]'), null);
    await settings.unmount();

    const knowledge = await renderAt("/knowledge");
    assert.equal(knowledge.container.querySelector('nav a[aria-current="page"]')?.textContent, "Knowledge");
    await knowledge.unmount();

    const chat = await renderAt("/");
    assert.equal(chat.container.querySelector("nav"), null);
    assert.ok(chat.container.querySelector("[aria-pressed]"));
    await chat.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("Back to chats carries one dot for the most pressing marker in the list: needs you, failed, unread, nothing otherwise", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  try {
    const status = (flags: Partial<SessionInfo["status"]>) => ({ ...session.status, ...flags });
    const dotAt = async (sessions: SessionInfo[], background: BackgroundSessions = noBackground) => {
      const view = await renderReact(
        <PathnameContext.Provider value="/settings">
          <LocaleProvider>
            <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
              <Sidebar
                server=""
                token="demo"
                isAdmin={false}
                sessions={sessions}
                activeSessionId={null}
                onSelect={() => {}}
                onNew={() => {}}
                onNavigate={() => {}}
                onUpdateAttributes={async () => session}
                background={background}
                onMoveSession={async () => session}
                onOpenAutomation={() => {}}
                onSetArchived={async () => {}}
                archivingSessionIds={[]}
                onDelete={async () => {}}
                onDisconnect={() => {}}
                githubUrl="https://github.com/thiesgerken/carapace"
              />
            </NextIntlClientProvider>
          </LocaleProvider>
        </PathnameContext.Provider>,
      );
      const dot = view.container.querySelector('nav a[href="/"] [title]');
      const found = dot ? [dot.getAttribute("title"), dot.querySelector("[aria-hidden]")!.className.match(/bg-\w+/)![0]] : null;
      await view.unmount();
      return found;
    };

    assert.equal(await dotAt([session]), null);
    assert.deepEqual(await dotAt([{ ...session, status: status({ unread: true }) }]), ["Unread sessions", "bg-primary"]);
    assert.deepEqual(
      await dotAt([
        { ...session, status: status({ unread: true }) },
        { ...session, session_id: "demo-2", status: status({ failed: true }) },
      ]),
      ["A session failed", "bg-destructive"],
    );
    // Ranked as a row ranks its own markers: needs you over failed over unread.
    assert.deepEqual(
      await dotAt([
        { ...session, status: status({ unread: true }) },
        { ...session, session_id: "demo-2", status: status({ failed: true }) },
        { ...session, session_id: "demo-3", status: status({ needs_you: true }) },
      ]),
      ["A session needs you", "bg-warning"],
    );
    // A running session shows its spinner in the list, not its unread dot, so it marks nothing here either.
    assert.equal(await dotAt([{ ...session, status: status({ running: true, unread: true }) }]), null);
    // A failed hidden background session: the list's background line marks it.
    const failedBackground = { ...noBackground, summaries: [{ owner: null, count: 2, running: false, failed: true }] };
    assert.deepEqual(await dotAt([session], failedBackground), ["A session failed", "bg-destructive"]);
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

import assert from "node:assert/strict";
import test from "node:test";
import { PathnameContext } from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { click, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";
import type { SessionInfo } from "@/lib/types";
import { LocaleProvider } from "./locale-provider";
import { Sidebar } from "./sidebar";

const lastActive = new Date().toISOString();
const session: SessionInfo = {
  session_id: "demo-1",
  origin: "user",
  owner: null,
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

test("a session that belongs to an automation shows the automation's name on its meta line", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ configured: false }))) as typeof fetch;
  try {
    const owned: SessionInfo = { ...session, owner: { kind: "automation", id: "digest", name: "Daily digest" } };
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
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => owned}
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
    assert.equal(row.children[1].textContent, "just nowDaily digest");
    // Inside the row the badge is no button of its own: a click on it opens the session.
    assert.equal(row.children[1].querySelector("button"), null);
    await view.unmount();
  } finally {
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
    const [titleLine, metaLine] = Array.from(row.children);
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
                withStatus("waiting", { needs_you: true, running: true, unread: true, failed: false }),
                withStatus("busy", { running: true, unread: true }),
                withStatus("answered", { unread: true }),
                withStatus("quiet", {}),
              ]}
              activeSessionId={null}
              onSelect={() => {}}
              onNew={() => {}}
              onNavigate={() => {}}
              onUpdateAttributes={async () => session}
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
      .map((row) => row.children[0].textContent);
    assert.deepEqual(titleLines, ["waitingNeeds you", "busyRunning", "answeredNew reply", "quiet"]);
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

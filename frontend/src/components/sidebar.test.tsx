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
  channel_type: "matrix",
  channel_ref: null,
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
};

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
    // The message count is followed by its screen reader label. Channel and knowledge state are left to the
    // session header, so neither "matrix" nor a committed-knowledge label shows up here.
    assert.equal(metaLine.textContent, "77 MB·33 messages·just now");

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

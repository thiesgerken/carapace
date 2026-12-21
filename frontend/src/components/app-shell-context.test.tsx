import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { AppRouterContext, type AppRouterInstance } from "next/dist/shared/lib/app-router-context.shared-runtime";
import { SearchParamsContext } from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { installDom, renderReact, runInAct } from "../../test/react-test-utils";
import type { SessionInfo } from "@/lib/types";
import { AppShellProvider, upsertSession, useAppShell, type AppShell } from "./app-shell-context";

function session(id: string, overrides: Partial<SessionInfo> = {}): SessionInfo {
  return {
    session_id: id,
    origin: "user",
    owner: null,
    visibility: "foreground",
    foreground_reason: null,
    foreground_cause: null,
    created_at: "2026-12-01T08:00:00Z",
    last_active: "2026-12-01T08:00:00Z",
    title: id,
    attributes: { private: false, archived: false, pinned: false, favorite: false, unattended: false, ask_mode: false, yolo_mode: false },
    budget: {},
    activated_rules: [],
    disabled_rules: [],
    message_count: 2,
    status: { needs_you: false, running: false, unread: false, failed: false },
    ...overrides,
  };
}

const noPending = new Map<string, SessionInfo["sandbox"]>();

test("a pushed session replaces its row, or comes first when the list didn't have it yet", () => {
  const older = session("older");
  const listed = session("listed");
  const replied = session("listed", { last_active: "2026-12-02T08:00:00Z", status: { needs_you: false, running: false, unread: true, failed: false } });

  const updated = upsertSession([older, listed], replied, noPending, false);
  assert.deepEqual(updated.map((entry) => [entry.session_id, entry.status.unread]), [["listed", true], ["older", false]]);

  const fresh = session("fresh", { last_active: "2026-12-03T08:00:00Z" });
  assert.deepEqual(upsertSession(updated, fresh, noPending, false).map((entry) => entry.session_id), ["fresh", "listed", "older"]);
});

test("a pushed archived session leaves a list without archived sessions and stays in one with them", () => {
  const archived = session("gone", { attributes: { ...session("gone").attributes, archived: true } });
  const current = [session("gone"), session("kept")];

  assert.deepEqual(upsertSession(current, archived, noPending, false).map((entry) => entry.session_id), ["kept"]);
  assert.deepEqual(upsertSession([session("kept")], archived, noPending, false).map((entry) => entry.session_id), ["kept"]);
  assert.equal(upsertSession(current, archived, noPending, true).find((entry) => entry.session_id === "gone")?.attributes.archived, true);
});

test("a pushed session keeps a sandbox update that is newer than the one it carries", () => {
  const stale = { exists: true, status: "stopped" as const, storage_present: true, updated_at: "2026-12-01T08:00:00Z" };
  const fresh = { exists: true, status: "running" as const, storage_present: true, updated_at: "2026-12-01T09:00:00Z" };

  const updated = upsertSession([session("a")], session("a", { sandbox: stale }), new Map([["a", fresh]]), false);
  assert.equal(updated[0].sandbox, fresh);
});

/** Starts *action* on the open session "a", opens *openMeanwhile* while its request runs, and returns the navigations. */
async function navigationsAfter(
  t: TestContext,
  action: (shell: AppShell) => Promise<unknown>,
  openMeanwhile: string,
): Promise<string[]> {
  t.after(installDom());
  const pushed: string[] = [];
  const router: AppRouterInstance = {
    push: (href) => void pushed.push(href), replace: () => {}, back: () => {}, forward: () => {}, refresh: () => {}, prefetch: () => {}, bfcacheId: "",
  };
  let answer: (response: Response) => void = () => assert.fail("no request was sent");
  t.mock.method(globalThis, "fetch", () => new Promise<Response>((resolve) => { answer = resolve; }));

  let shell: AppShell | null = null;
  function Probe() {
    shell = useAppShell();
    return null;
  }
  const page = (sessionId: string) => (
    <AppRouterContext.Provider value={router}>
      <SearchParamsContext.Provider value={new URLSearchParams({ session: sessionId })}>
        <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
          <AppShellProvider><Probe /></AppShellProvider>
        </NextIntlClientProvider>
      </SearchParamsContext.Provider>
    </AppRouterContext.Provider>
  );

  const view = await renderReact(page("a"));
  let running: Promise<unknown> = Promise.resolve();
  await runInAct(() => { running = action(shell!); });
  await view.rerender(page(openMeanwhile));
  await runInAct(async () => {
    answer(Response.json(session("a", { attributes: { ...session("a").attributes, archived: true } })));
    await running;
  });
  await view.unmount();
  return pushed;
}

for (const [name, action] of [
  ["archiving", (shell: AppShell) => shell.onUpdateSessionAttributes("a", { archived: true })],
  ["deleting", (shell: AppShell) => shell.onDeleteSession("a", { skipUnpushedWarning: true })],
] as const) {
  test(`${name} the open session goes home`, async (t) => {
    assert.deepEqual(await navigationsAfter(t, action, "a"), ["/"]);
  });

  test(`${name} a session stays on another one opened while the request ran`, async (t) => {
    assert.deepEqual(await navigationsAfter(t, action, "b"), []);
  });
}

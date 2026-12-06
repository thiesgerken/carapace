import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { installDom, renderReact, runInAct } from "../../test/react-test-utils";
import type { AutomationDefinition, SessionInfo } from "@/lib/types";
import { AutomationsView } from "./automations-view";
import { LocaleProvider } from "./locale-provider";

const originalFetch = globalThis.fetch;
const planning: AutomationDefinition = {
  id: "planning",
  name: "Planning",
  enabled: true,
  triggers: [],
  prompt: "Plan the week.",
  private: false,
  unattended: false,
  ask_mode: false,
  yolo_mode: false,
  archive_previous_sessions: false,
  start_in_background: false,
  persistent_session_id: "chat-1",
  memory_enabled: false,
  memory_context: false,
};
const run = { trigger_kind: "cron", triggered_at: "2026-12-06T07:00:00Z", automation_id: "planning" };

function session(id: string, title: string, extra: Partial<SessionInfo> = {}): SessionInfo {
  return {
    session_id: id,
    title,
    visibility: "foreground",
    attributes: { archived: false, unattended: false },
    latest_automation_run: null,
    ...extra,
  } as SessionInfo;
}

test.afterEach(() => {
  Object.defineProperty(globalThis, "fetch", { configurable: true, writable: true, value: originalFetch });
});

test("the page loads the automation's runs and the assignable chats from the server, background ones included", async () => {
  const restoreDom = installDom();
  const urls: string[] = [];
  Object.defineProperty(globalThis, "fetch", {
    configurable: true,
    writable: true,
    value: async (input: string | URL | Request) => {
      const url = new URL(String(input));
      urls.push(`${url.pathname}${url.search}`);
      if (url.pathname === "/api/automations") return Response.json({ automations: [planning] });
      if (url.pathname !== "/api/sessions") return new Response(null, { status: 404 });
      const items =
        url.searchParams.get("owner") === "none"
          ? [
              session("chat-bg", "Phone plans", { visibility: "background" }),
              session("chat-unattended", "Nightly", { attributes: { archived: false, unattended: true } } as Partial<SessionInfo>),
            ]
          : [
              session("run-bg", "Morning run", { visibility: "background", latest_automation_run: run } as Partial<SessionInfo>),
              session("chat-1", "Week planning", { latest_automation_run: run } as Partial<SessionInfo>),
            ];
      return Response.json({ items, has_more: false, next_cursor: null });
    },
  });

  try {
    const view = await renderReact(
      <LocaleProvider>
        <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
          <AutomationsView server="https://carapace.example.test" token="t" onSessionActivated={() => {}} />
        </NextIntlClientProvider>
      </LocaleProvider>,
    );
    await runInAct(() => sleep(20));

    const text = view.container.textContent ?? "";
    assert.match(text, /Morning run/);
    assert.match(text, /Week planning/);
    const options = Array.from(view.container.querySelectorAll("#automations-session-options option")).map(
      (option) => option.getAttribute("value"),
    );
    // Unowned chats and the automation's own sessions, attended and unarchived; never the sidebar's loaded list.
    assert.deepEqual(options, ["chat-bg", "run-bg", "chat-1"]);
    assert.ok(urls.includes("/api/sessions?owner=automation%3Aplanning&limit=20&include_archived=true"));
    assert.ok(urls.includes("/api/sessions?owner=none&limit=50"));
    await view.unmount();
  } finally {
    restoreDom();
  }
});

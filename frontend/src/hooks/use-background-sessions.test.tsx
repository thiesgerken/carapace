import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import type { SessionInfo } from "@/lib/types";
import { useBackgroundSessions, type BackgroundSessions } from "./use-background-sessions";
import { installDom, renderReact, runInAct } from "../../test/react-test-utils";

const originalFetch = globalThis.fetch;
const mail = { kind: "automation" as const, id: "mail", name: "Mail triage" };

function run(sessionId: string, visibility: SessionInfo["visibility"] = "background"): SessionInfo {
  return { session_id: sessionId, owner: mail, visibility, attributes: { archived: false } } as SessionInfo;
}

function HookHarness({ onResult }: { onResult: (result: BackgroundSessions) => void }) {
  onResult(useBackgroundSessions("https://carapace.example.test", "token-1", true));
  return null;
}

test.afterEach(() => {
  Object.defineProperty(globalThis, "fetch", { configurable: true, writable: true, value: originalFetch });
});

test("a revealed hint loads its background sessions page by page and follows pushed rows", async () => {
  const restoreDom = installDom();
  const urls: string[] = [];
  Object.defineProperty(globalThis, "fetch", {
    configurable: true,
    writable: true,
    value: async (input: string | URL | Request) => {
      const url = new URL(String(input));
      urls.push(`${url.pathname}${url.search}`);
      if (url.pathname.endsWith("/background-summary")) return Response.json([{ owner: mail, count: 7, running: false, failed: false }]);
      const cursor = url.searchParams.get("cursor");
      return Response.json(
        cursor
          ? { items: [run("r6"), run("r7")], has_more: false, next_cursor: null }
          : { items: ["r1", "r2", "r3", "r4", "r5"].map((id) => run(id)), has_more: true, next_cursor: "c1" },
      );
    },
  });
  let latest: BackgroundSessions | null = null;
  const loaded = (): string[] => (latest!.reveal.get("automation:mail") ?? []).map((session) => session.session_id);

  try {
    const view = await renderReact(<HookHarness onResult={(result) => (latest = result)} />);
    await runInAct(() => sleep(10));
    assert.deepEqual(latest!.summaries, [{ owner: mail, count: 7, running: false, failed: false }]);

    await runInAct(async () => {
      latest!.showMore("automation:mail");
      await sleep(10);
    });
    assert.deepEqual(loaded(), ["r1", "r2", "r3", "r4", "r5"]);
    await runInAct(async () => {
      latest!.showMore("automation:mail");
      await sleep(10);
    });
    assert.deepEqual(loaded(), ["r1", "r2", "r3", "r4", "r5", "r6", "r7"]);
    assert.deepEqual(urls.slice(1), [
      "/api/sessions?visibility=background&owner=automation%3Amail&limit=5&include_message_count=true",
      "/api/sessions?visibility=background&owner=automation%3Amail&limit=5&include_message_count=true&cursor=c1",
    ]);

    // Brought forward elsewhere: it leaves the page. A new background run of the same owner joins it on top.
    await runInAct(() => latest!.noteSession(run("r3", "foreground"), run("r3")));
    await runInAct(() => latest!.noteSession(run("r8"), undefined));
    assert.deepEqual(loaded(), ["r8", "r1", "r2", "r4", "r5", "r6", "r7"]);

    // Both pushes may change the counts: one summary request for the two, after the debounce.
    await runInAct(() => sleep(1_100));
    assert.equal(urls.filter((url) => url.endsWith("/background-summary")).length, 2);

    await runInAct(() => latest!.hide("automation:mail"));
    assert.equal(latest!.reveal.has("automation:mail"), false);
    await view.unmount();
  } finally {
    restoreDom();
  }
});

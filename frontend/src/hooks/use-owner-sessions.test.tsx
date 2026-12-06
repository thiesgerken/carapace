import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import type { SessionInfo } from "@/lib/types";
import { useOwnerSessions } from "./use-owner-sessions";
import { installDom, renderReact, runInAct } from "../../test/react-test-utils";

const originalFetch = globalThis.fetch;
type Result = ReturnType<typeof useOwnerSessions>;

function session(sessionId: string): SessionInfo {
  return { session_id: sessionId, attributes: { archived: false } } as SessionInfo;
}

function Harness({ reloadKey, onResult }: { reloadKey: number; onResult: (result: Result) => void }) {
  onResult(
    useOwnerSessions("https://carapace.example.test", "t", { kind: "automation", id: "mail" }, { limit: 2, includeArchived: true }, reloadKey),
  );
  return null;
}

/** Serves the first page right away and holds every later page until *release* is called. */
function installFetch(): { urls: string[]; release: () => void } {
  const urls: string[] = [];
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  Object.defineProperty(globalThis, "fetch", {
    configurable: true,
    writable: true,
    value: async (input: string | URL | Request) => {
      const url = new URL(String(input));
      urls.push(url.search);
      if (!url.searchParams.get("cursor")) {
        return Response.json({ items: [session("r1"), session("r2")], has_more: true, next_cursor: "c1" });
      }
      await held;
      return Response.json({ items: [session("r3")], has_more: false, next_cursor: null });
    },
  });
  return { urls, release: () => release() };
}

test.afterEach(() => {
  Object.defineProperty(globalThis, "fetch", { configurable: true, writable: true, value: originalFetch });
});

test("a second Load more while a page is out loads nothing more", async () => {
  const restoreDom = installDom();
  const { urls, release } = installFetch();
  let latest: Result | null = null;
  try {
    const view = await renderReact(<Harness reloadKey={0} onResult={(result) => (latest = result)} />);
    await runInAct(() => sleep(10));

    await runInAct(async () => {
      const first = latest!.loadMore();
      const second = latest!.loadMore();
      release();
      await Promise.all([first, second]);
    });

    assert.deepEqual(latest!.sessions.map((s) => s.session_id), ["r1", "r2", "r3"]);
    assert.equal(urls.filter((search) => search.includes("cursor=c1")).length, 1);
    await view.unmount();
  } finally {
    restoreDom();
  }
});

test("a page that answers after a reload is dropped", async () => {
  const restoreDom = installDom();
  const { release } = installFetch();
  let latest: Result | null = null;
  try {
    const view = await renderReact(<Harness reloadKey={0} onResult={(result) => (latest = result)} />);
    await runInAct(() => sleep(10));
    let pending: Promise<void> | null = null;
    await runInAct(() => {
      pending = latest!.loadMore();
    });

    await view.rerender(<Harness reloadKey={1} onResult={(result) => (latest = result)} />);
    await runInAct(async () => {
      release();
      await pending;
      await sleep(10);
    });

    assert.deepEqual(latest!.sessions.map((s) => s.session_id), ["r1", "r2"]);
    await view.unmount();
  } finally {
    restoreDom();
  }
});

import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { installDom, renderReact, runInAct } from "../../test/react-test-utils";
import type { HomeData } from "@/lib/types";

import { HomeView } from "./home-view";

const SERVER = "https://carapace.example.test";

const EMPTY: HomeData = {
  notices: { pending_approvals: [], failed_memory_tasks: 0, outdated_memory_records: 0, memory_budget: null },
};

const FULL: HomeData = {
  notices: {
    pending_approvals: [{ session_id: "s3", session_title: "Deploy" }, { session_id: "s4", session_title: null }],
    failed_memory_tasks: 2,
    outdated_memory_records: 0,
    memory_budget: { metric: "cost", used_usd: "0.92", limit_usd: "1.00", window: "day" },
  },
};

async function renderHome(data: HomeData) {
  const restore = installDom();
  // next/link's prefetch observer reaches for `self`, which jsdom globals don't install.
  Object.defineProperty(globalThis, "self", { configurable: true, writable: true, value: window });
  // The composer asks for the pointer type; jsdom has no matchMedia.
  window.matchMedia = ((query: string) => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    assert.equal(new URL(String(input)).pathname, "/api/home");
    return Response.json(data);
  }) as typeof fetch;
  const view = await renderReact(
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      <HomeView server={SERVER} agentName="carapace" onStart={async () => true} />
    </NextIntlClientProvider>,
  );
  await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));
  return {
    view,
    links: () => Array.from(view.container.querySelectorAll("a"), (link) => [link.textContent, link.getAttribute("href")]),
    async cleanup() {
      await view.unmount();
      globalThis.fetch = originalFetch;
      delete (globalThis as { self?: unknown }).self;
      restore();
    },
  };
}

test("home shows the tortoise and only the non-zero notices, linking by id", async () => {
  const home = await renderHome(FULL);
  try {
    const text = home.view.container.textContent ?? "";
    assert.doesNotMatch(text, /outdated/);
    assert.equal(home.view.container.querySelector("svg.home-tortoise")?.getAttribute("aria-hidden"), "true");
    const caption = home.view.container.querySelector("figcaption")?.textContent;
    assert.ok(caption && Object.values(messages.home.tortoise).includes(caption), `unexpected caption ${caption}`);

    assert.deepEqual(home.links(), [
      ["2 sessions waiting for approval", "/?session=s3"],
      ["2 failed memory tasks", "/memory/tasks?status=failed"],
      ["Memory budget today: $0.92 of $1.00", "/settings/account#memory"],
    ]);
  } finally {
    await home.cleanup();
  }
});

test("without notices, home is the composer and the tortoise", async () => {
  const home = await renderHome(EMPTY);
  try {
    assert.ok(home.view.container.querySelector("textarea"));
    assert.ok(home.view.container.querySelector("figcaption"));
    assert.deepEqual(home.links(), []);
  } finally {
    await home.cleanup();
  }
});

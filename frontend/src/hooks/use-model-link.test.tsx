import assert from "node:assert/strict";
import test from "node:test";

import { effectiveDefaults } from "../../test/default-models";
import { click, installDom, renderReact, runInAct } from "../../test/react-test-utils";

import { useDefaultModels } from "./use-default-models";
import { useModelLink } from "./use-model-link";

const settle = () => runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));

function Link({ sessionId }: { sessionId: string }) {
  const [linked, toggle] = useModelLink(useDefaultModels("https://carapace.example.test", ""), sessionId);
  return <button onClick={toggle}>{linked ? "linked" : "unlinked"}</button>;
}

/** Renders the link while the user's defaults still load. *finishLoading* answers with them, or fails for null. */
async function renderLink(platform: { agent: string; sentinel: string }, own: { agent?: string; sentinel?: string } | null = {}) {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  let answer = (_response: Response) => {};
  globalThis.fetch = (() => new Promise<Response>((resolve) => { answer = resolve; })) as typeof fetch;
  const view = await renderReact(<Link key="link" sessionId="s1" />);
  return {
    state: () => view.container.textContent,
    toggle: () => click(view.container.querySelector("button")!),
    open: (sessionId: string) => view.rerender(<Link key="link" sessionId={sessionId} />),
    async finishLoading() {
      answer(own === null ? Response.json({ detail: "boom" }, { status: 500 }) : Response.json({
        server_defaults: { models: platform, budget: {}, memory_prompt_budget_tokens: 4000 },
        effective_default_models: effectiveDefaults(own, platform),
        available_models: [],
        settings: { timezone: "UTC", default_models: own, memory: { auto_mode: false, budget: {}, prompt_budget_tokens: null } },
      }));
      await settle();
    },
    async cleanup() {
      await view.unmount();
      globalThis.fetch = originalFetch;
      restore();
    },
  };
}

const SAME = { agent: "large", sentinel: "large" };
const DIFFERENT = { agent: "large", sentinel: "small" };

for (const [name, platform, own, expected] of [
  ["equal platform defaults link", SAME, {}, "linked"],
  ["different platform defaults don't", DIFFERENT, {}, "unlinked"],
  ["a user's own default can make them different", SAME, { sentinel: "small" }, "unlinked"],
  ["a user's own default can make them equal", DIFFERENT, { sentinel: "large" }, "linked"],
  ["defaults that can't be loaded don't link", SAME, null, "unlinked"],
] as const) test(name, async () => {
  const link = await renderLink(platform, own);
  try {
    assert.equal(link.state(), "unlinked");
    await link.finishLoading();
    assert.equal(link.state(), expected);
  } finally {
    await link.cleanup();
  }
});

test("the user's choice stays when the defaults arrive, and ends with the session", async () => {
  const link = await renderLink(SAME);
  try {
    await link.toggle();
    await link.toggle();
    assert.equal(link.state(), "unlinked");
    await link.finishLoading();
    assert.equal(link.state(), "unlinked");
    await link.open("s2");
    assert.equal(link.state(), "linked");
  } finally {
    await link.cleanup();
  }
});

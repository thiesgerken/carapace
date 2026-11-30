import assert from "node:assert/strict";
import test from "node:test";

import { flushReact, installDom, renderReact, runInAct } from "../../test/react-test-utils";

import { SkillIcon } from "./skill-icon";

/** Renders *icon* and waits for DynamicIcon's on-demand import of a lucide icon. */
async function rendered(icon: string | null) {
  const view = await renderReact(<SkillIcon icon={icon} className="h-4 w-4" />);
  await runInAct(() => new Promise((resolve) => setTimeout(resolve, 50)));
  await flushReact();
  return view;
}

test("an emoji icon renders as decorative text", async () => {
  const restore = installDom();
  try {
    const view = await rendered("🌦️");
    const span = view.container.querySelector("span");
    assert.equal(span?.textContent, "🌦️");
    assert.equal(span?.getAttribute("aria-hidden"), "true");
    await view.unmount();
  } finally {
    restore();
  }
});

test("a lucide icon renders that icon, loaded on demand", async () => {
  const restore = installDom();
  try {
    const view = await rendered("lucide:cloud-sun");
    const svg = view.container.querySelector("svg");
    assert.ok(svg);
    assert.match(svg.getAttribute("class") ?? "", /lucide-cloud-sun/);
    assert.equal(svg.getAttribute("aria-hidden"), "true");
    await view.unmount();
  } finally {
    restore();
  }
});

test("no icon and a lucide name this version lacks render nothing, without an error", async () => {
  const restore = installDom();
  const errors: unknown[] = [];
  const originalError = console.error;
  console.error = (...args: unknown[]) => errors.push(args);
  try {
    for (const icon of [null, "", "lucide:no-such-icon-anywhere"]) {
      const view = await rendered(icon);
      assert.equal(view.container.innerHTML, "", `${icon} rendered something`);
      await view.unmount();
    }
    assert.deepEqual(errors, []);
  } finally {
    console.error = originalError;
    restore();
  }
});

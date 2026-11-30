import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { click, installDom, renderReact, runInAct } from "../../test/react-test-utils";
import type { KnowledgeSkillBuild } from "@/lib/api";

import { SkillBuildPanel } from "./skill-build-panel";

const KEY = "9f2b6c1e4d8a3f7b0c5e2d9a6b1f4c8e7d3a0b5c2e9f6d1a8b4c7e0f3a6d9b2c";

const failed: KnowledgeSkillBuild = { state: "failed", key: KEY, commands: {}, log_tail: "error: flake.lock is missing nixpkgs", description: null, icon: null, overridden: false };
const building: KnowledgeSkillBuild = { state: "building", key: KEY, commands: {}, log_tail: "", description: null, icon: null, overridden: false };

const retryButton = (container: HTMLElement) =>
  Array.from(container.querySelectorAll("button")).find((button) => button.textContent?.trim() === "Retry");

test("a failed build shows its log and key, and Retry asks for a retry", async () => {
  const restore = installDom();
  const retries: string[] = [];
  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <SkillBuildPanel build={failed} onRetry={async () => void retries.push("retry")} />
      </NextIntlClientProvider>,
    );
    const text = view.container.textContent ?? "";
    assert.match(text, /Failed/);
    assert.match(text, /error: flake\.lock is missing nixpkgs/);
    assert.match(text, /9f2b6c1e4d8a/);

    const retry = retryButton(view.container);
    assert.ok(retry);
    await click(retry);
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));

    assert.deepEqual(retries, ["retry"]);
    await view.unmount();
  } finally {
    restore();
  }
});

test("a refused retry shows the server's reason", async () => {
  const restore = installDom();
  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <SkillBuildPanel build={failed} onRetry={async () => { throw new Error("Only a failed build can be retried"); }} />
      </NextIntlClientProvider>,
    );
    await click(retryButton(view.container)!);
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));

    assert.match(view.container.textContent ?? "", /Only a failed build can be retried/);
    await view.unmount();
  } finally {
    restore();
  }
});

test("a running build says so and offers no retry", async () => {
  const restore = installDom();
  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <SkillBuildPanel build={building} onRetry={async () => {}} />
      </NextIntlClientProvider>,
    );
    assert.match(view.container.textContent ?? "", /Building/);
    assert.equal(retryButton(view.container), undefined);
    await view.unmount();
  } finally {
    restore();
  }
});

import assert from "node:assert/strict";
import test from "node:test";
import type { ReactNode } from "react";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { automation, run } from "../../test/automation-fixtures";
import { click, installDom, renderReact } from "../../test/react-test-utils";
import type { Automation } from "@/lib/types";
import { AutomationCard } from "./automation-card";
import { LocaleProvider } from "./locale-provider";

const NOW = Date.UTC(2026, 11, 6, 12);

function intl(node: ReactNode) {
  return (
    <LocaleProvider>
      <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
        {node}
      </NextIntlClientProvider>
    </LocaleProvider>
  );
}

async function renderCard(entry: Automation, calls: string[] = []) {
  return renderReact(
    intl(
      <AutomationCard
        automation={entry}
        now={NOW}
        onSetEnabled={async (enabled) => void calls.push(`enabled ${enabled}`)}
        onRun={async () => void calls.push("run")}
      />,
    ),
  );
}

const withRuns = (...runs: ReturnType<typeof run>[]): Automation => automation({
  summary: { ...automation().summary, recent_runs: runs },
});

test("a card says what triggers the automation, when it runs next and how its last run went, in every state", async () => {
  const restore = installDom();
  try {
    const cases: [string, Automation, string[]][] = [
      ["never ran", automation(), ["At 7:00 AM", "Next runtomorrow", "Last runnever ran", "No runs yet"]],
      ["ok", withRuns(run("r2", "ok", 60), run("r1", "ok", 1500)), ["ok · 58 minutes ago"]],
      ["failed", withRuns(run("r2", "failed", 120), run("r1", "ok", 1500)), ["failed · 1 hour ago"]],
      ["running", withRuns(run("r2", "running", 2)), ["running · 1 minute ago"]],
      ["queued", withRuns(run("r2", "queued", 0), run("r1", "ok", 1500)), ["queued · just now"]],
      ["paused", automation({ enabled: false, summary: { ...withRuns(run("r1", "ok", 4000)).summary, next_run_at: null } }), ["Next runPaused", "ok · 2 days ago"]],
    ];
    for (const [state, entry, texts] of cases) {
      const view = await renderCard(entry);
      const text = view.container.textContent!;
      for (const expected of texts) assert.ok(text.includes(expected), `${state}: "${expected}" in "${text}"`);
      assert.equal(view.container.querySelector("a")!.getAttribute("href"), "/automations?automation=digest", state);
      assert.equal(view.container.querySelector('[role="switch"]')!.getAttribute("aria-checked"), String(entry.enabled), state);
      await view.unmount();
    }
  } finally {
    restore();
  }
});

test("the strip shows the latest runs oldest first and names their outcomes, not only their colour", async () => {
  const restore = installDom();
  try {
    const view = await renderCard(
      withRuns(run("r5", "queued", 1), run("r4", "running", 2), run("r3", "failed", 60), run("r2", "ok", 120), run("r1", "ok", 180)),
    );
    const strip = view.container.querySelector('[role="img"]')!;
    assert.equal(strip.getAttribute("aria-label"), "Latest 5 runs: 2 ok, 1 failed, 1 running, 1 queued");
    assert.deepEqual(
      Array.from(strip.children, (bar) => bar.getAttribute("title")!.split(" · ")[0]),
      ["ok", "ok", "failed", "running", "queued"],
    );
    await view.unmount();
  } finally {
    restore();
  }
});

test("the card's switch and run button act on the automation without opening it", async () => {
  const restore = installDom();
  try {
    const calls: string[] = [];
    const view = await renderCard(automation(), calls);
    await click(view.container.querySelector('[role="switch"]')!);
    await click(view.container.querySelector('button[aria-label="Run now"]')!);
    assert.deepEqual(calls, ["enabled false", "run"]);
    assert.equal(view.container.querySelector('[role="switch"]')!.getAttribute("aria-label"), "Daily digest enabled");
    await view.unmount();
  } finally {
    restore();
  }
});

test("the card's switch stays quiet when on: a neutral track, the accent only on its knob", async () => {
  const restore = installDom();
  try {
    const view = await renderCard(automation());
    const track = view.container.querySelector('[role="switch"] > span')!;
    assert.ok(track.className.includes("bg-muted-foreground/30"));
    assert.ok(track.firstElementChild!.className.includes("bg-primary"));
    await view.unmount();
  } finally {
    restore();
  }
});

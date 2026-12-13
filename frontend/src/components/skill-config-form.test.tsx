import assert from "node:assert/strict";
import test from "node:test";

import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { click, installDom, renderReact } from "../../test/react-test-utils";
import type { KnowledgeSkillConfig } from "@/lib/api";

import { nixError, SkillConfigForm } from "./skill-config-form";

test("the form leads with Nix's last error, without the trace or the ignored cache noise", () => {
  const log = [
    "error (ignored): SQLite database '/tmp/.cache/nix/eval-cache-v6/x.sqlite' is busy",
    "error:",
    "       … in the condition of the assert statement",
    "         at «github:thiesgerken/carapace/1bf14e5»/nix/skills/default.nix:82:11:",
    "       error: skill ferret: no value for its setting FERRET_URL; set it in skills/config.json",
  ].join("\n");

  assert.equal(nixError(log), "skill ferret: no value for its setting FERRET_URL; set it in skills/config.json");
  assert.equal(nixError("The skill has no valid manifest; see docs/skill-flakes.md."), "The skill has no valid manifest; see docs/skill-flakes.md.");
});

function form(skill: KnowledgeSkillConfig, saves: unknown[]) {
  return (
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      <SkillConfigForm server="https://carapace.example.test" skill={skill} saving={false} onSave={(...args) => saves.push(args)} />
    </NextIntlClientProvider>
  );
}

test("Save removes stale keys even on a disabled skill without any declared inputs", async () => {
  const restore = installDom();
  const saves: unknown[] = [];
  const skill: KnowledgeSkillConfig = {
    name: "weather", enabled: false, state: "succeeded", detail: "", settings: [], credentials: [],
    stale_settings: ["OLD_CITY"], stale_credentials: ["OLD_TOKEN"],
  };
  try {
    const view = await renderReact(form(skill, saves));
    const rows = Array.from(view.container.querySelectorAll("code"));
    assert.deepEqual(rows.map((row) => row.textContent), ["OLD_CITY", "OLD_TOKEN"]);
    for (const row of rows) assert.match(row.parentElement?.textContent ?? "", /no longer uses this key\. Saving removes it/);
    const save = view.container.querySelector<HTMLButtonElement>('button[type="submit"]')!;
    assert.equal(save.disabled, false);
    await click(save);
    assert.deepEqual(saves, [[false, { OLD_CITY: null }, { OLD_TOKEN: null }]]);
    await view.unmount();
  } finally {
    restore();
  }
});

test("removing a stale key leaves values that arrived with the declarations alone", async () => {
  const restore = installDom();
  const saves: unknown[] = [];
  try {
    const building: KnowledgeSkillConfig = {
      name: "weather", enabled: true, state: "building", detail: "", settings: null, credentials: null,
      stale_settings: [], stale_credentials: [],
    };
    const view = await renderReact(form(building, saves));
    const save = view.container.querySelector<HTMLButtonElement>('button[type="submit"]')!;
    assert.equal(save.disabled, true);
    await view.rerender(form({
      ...building, state: "failed", detail: "error: unknown setting FORMAT",
      settings: [{ name: "DAYS", type: "int", description: "Days", value: 3, default: null, missing: false }],
      credentials: [], stale_settings: ["FORMAT"],
    }, saves));
    assert.equal(view.container.querySelector<HTMLInputElement>("#skill-setting-DAYS")?.value, "3");
    assert.equal(save.disabled, false);
    await click(save);
    assert.deepEqual(saves, [[true, { FORMAT: null }, {}]]);
    await view.unmount();
  } finally {
    restore();
  }
});

import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { click, flushReact, installDom, renderReact, runInAct } from "../../test/react-test-utils";
import type { KnowledgeSkillBuild, KnowledgeSkillConfig, KnowledgeSkillDetail, KnowledgeSkillsConfig } from "@/lib/api";

import { SkillView } from "./skill-view";

const SERVER = "https://carapace.example.test";
const KEY = "9f2b6c1e4d8a3f7b0c5e2d9a6b1f4c8e7d3a0b5c2e9f6d1a8b4c7e0f3a6d9b2c";

const built: KnowledgeSkillBuild = {
  state: "succeeded",
  key: KEY,
  commands: { forecast: { description: "Print the forecast", needs: { domains: ["api.weather.example"], credentials: {}, tunnels: [], oauth: {} } } },
  log_tail: "",
  description: "Weather forecasts for a city.",
  icon: "🌦️",
  overridden: false,
};

const weather: KnowledgeSkillDetail = {
  name: "weather",
  origin: "./weather",
  origin_link: null,
  locked_rev: null,
  locked_at: null,
  update: null,
  local: true,
  path: "skills/weather",
  build: built,
  skill_md: "# Weather\n\nRun `forecast <city>`.\n",
  skill_files: ["SKILL.md"],
};

const tracker: KnowledgeSkillDetail = {
  name: "tracker",
  origin: "github:someone/tracker",
  origin_link: { url: `https://github.com/someone/tracker/tree/${"a".repeat(40)}`, label: "github.com/someone/tracker", dir: "skills/tracker", ref: null },
  locked_rev: "a".repeat(40),
  locked_at: "2026-11-01T00:00:00Z",
  update: { state: "available", available_rev: "b".repeat(40), available_at: "2026-11-20T00:00:00Z", detail: "" },
  local: false,
  path: null,
  build: { ...built, commands: {}, description: "Track parcels." },
  skill_md: "# Tracker\n\nShared instructions.\n",
  skill_files: ["SKILL.md"],
};

function configOf(...skills: Partial<KnowledgeSkillConfig>[]): KnowledgeSkillsConfig {
  return {
    base: "c".repeat(40),
    skills: skills.map((skill) => ({
      name: "", enabled: true, state: "succeeded", detail: "", settings: [], credentials: [], stale_settings: [], stale_credentials: [], ...skill,
    })),
  };
}

/** Answers the skill page's requests from *skills*, recording every one but the config and credential reads. */
function serve(skills: Record<string, KnowledgeSkillDetail>, config: KnowledgeSkillsConfig, requests: string[]) {
  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const path = new URL(String(input)).pathname;
    if (path === "/api/knowledge/skills/config") return Response.json(config);
    requests.push(`${method} ${path}`);
    const name = decodeURIComponent(path.split("/")[4]);
    if (path.endsWith("/build/retry")) return Response.json({ ...skills[name].build, state: "building", log_tail: "" });
    if (path.endsWith("/updates/apply")) return Response.json({});
    const skill = skills[name];
    return skill ? Response.json(skill) : Response.json({ detail: `skills/flake.nix lists no skill ${name}` }, { status: 404 });
  }) as typeof fetch;
}

async function renderSkill(name: string) {
  const view = await renderReact(
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      <SkillView server={SERVER} name={name} onUninstalled={() => {}} />
    </NextIntlClientProvider>,
  );
  await flushReact();
  return view;
}

const button = (container: HTMLElement, label: string) =>
  Array.from(container.querySelectorAll("button")).find((element) => element.textContent?.trim() === label);

test("a local skill's page shows its card, build, settings, SKILL.md and a link to its files", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = serve({ weather }, configOf({ name: "weather" }), []);
  try {
    const view = await renderSkill("weather");
    const text = view.container.textContent ?? "";
    assert.equal(view.container.querySelector("h1")?.textContent, "weather");
    // The skill's icon heads its card.
    assert.equal(view.container.querySelector("h1")?.previousElementSibling?.textContent, "🌦️");
    assert.match(text, /Weather forecasts for a city\./);
    assert.match(text, /Built/);
    assert.match(text, /reaches api\.weather\.example/);
    assert.ok(button(view.container, "Save"), "the settings form");
    assert.match(text, /Run forecast <city>\./);
    assert.equal(view.container.querySelector('a[href="/knowledge?path=skills%2Fweather"]')?.textContent, "Files");
    // A local skill is a directory of the repo: no Uninstall.
    assert.equal(button(view.container, "Uninstall"), undefined);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a shared skill's page reads SKILL.md from its build, has no files link and applies its update", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  globalThis.fetch = serve({ tracker }, configOf({ name: "tracker" }), requests);
  try {
    const view = await renderSkill("tracker");
    const text = view.container.textContent ?? "";
    assert.match(text, /Shared instructions\./);
    // The origin links to its source on its own line, the full flake reference in the tooltip; locked rev, date
    // and the update verdict share the line below it.
    const link = view.container.querySelector<HTMLAnchorElement>('a[href^="https://github.com/someone/tracker/tree/"]');
    assert.equal(link?.textContent, "github.com/someone/tracker");
    assert.equal(link?.title, "github:someone/tracker");
    assert.equal(link?.parentElement?.textContent, "github.com/someone/tracker· skills/tracker");
    assert.equal(link?.parentElement?.nextElementSibling?.textContent, "aaaaaaaNov 1, 2026·Update availablebbbbbbbNov 20, 2026Update");
    assert.equal(view.container.querySelector('a[href^="/knowledge"]'), null);

    await click(button(view.container, "Update")!);
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));

    assert.deepEqual(requests, [
      "GET /api/knowledge/skills/tracker",
      "POST /api/knowledge/skills/updates/apply",
      "GET /api/knowledge/skills/tracker",
    ]);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a skill that is off has its page, marked off, with the form to turn it on", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = serve({ weather }, configOf({ name: "weather", enabled: false }), []);
  try {
    const view = await renderSkill("weather");
    const card = view.container.querySelector("section");
    assert.match(card?.textContent ?? "", /off/);
    const enabled = Array.from(view.container.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'))[0];
    assert.equal(enabled.checked, false);
    // What "off" means is spelled out next to the checkbox, not only in a tooltip.
    const hint = view.container.querySelector(`[id="${enabled.getAttribute("aria-describedby")}"]`);
    assert.match(hint?.textContent ?? "", /ignored as if skills\/flake\.nix didn't list it/);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a broken skill shows the evaluation error and retries its build", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  const broken: KnowledgeSkillDetail = {
    ...weather,
    build: { ...built, state: "failed", commands: {}, description: null, log_tail: "error: attribute 'mkSkill' missing" },
    skill_md: null,
    skill_files: [],
  };
  globalThis.fetch = serve({ weather: broken }, configOf({ name: "weather" }), requests);
  try {
    const view = await renderSkill("weather");
    assert.match(view.container.textContent ?? "", /error: attribute 'mkSkill' missing/);
    assert.match(view.container.textContent ?? "", /SKILL\.md shows once the build has read it\./);

    await click(button(view.container, "Retry")!);
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));

    assert.deepEqual(requests, ["GET /api/knowledge/skills/weather", "POST /api/knowledge/skills/weather/build/retry"]);
    assert.match(view.container.textContent ?? "", /Building/);
    assert.equal(button(view.container, "Retry"), undefined);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a name the flake does not list says so", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = serve({}, configOf(), []);
  try {
    const view = await renderSkill("gone");
    assert.equal(view.container.querySelector('[role="alert"]')?.textContent, "skills/flake.nix lists no skill gone");

    // The next name starts without the last one's error.
    globalThis.fetch = (async () => new Promise<Response>(() => {})) as typeof fetch;
    await view.rerender(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <SkillView server={SERVER} name="weather" onUninstalled={() => {}} />
      </NextIntlClientProvider>,
    );
    assert.equal(view.container.querySelector('[role="alert"]'), null);
    assert.match(view.container.textContent ?? "", /Loading/);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a shared skill's page uninstalls it after the confirmation and leaves", async () => {
  const restore = installDom();
  window.HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  window.HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.open = false;
    this.dispatchEvent(new window.Event("close"));
  };
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  const page = serve({ tracker }, configOf({ name: "tracker" }), requests);
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    if (path.endsWith("/uninstall/preview")) {
      requests.push(`POST ${path}`);
      return Response.json({ id: "preview-1", name: "tracker", config_entry: false, directory: null });
    }
    if (path.endsWith("/commit")) {
      requests.push(`POST ${path}`);
      return Response.json({ checked_at: null, checking: false, check_error: null, config_error: null, skills_error: null, skills: [] });
    }
    return page(input, init);
  }) as typeof fetch;
  let left = false;
  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <SkillView server={SERVER} name="tracker" onUninstalled={() => (left = true)} />
      </NextIntlClientProvider>,
    );
    await flushReact();
    await click(button(view.container, "Uninstall")!);
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));
    const dialog = view.container.querySelector("dialog")!;
    assert.match(dialog.textContent ?? "", /its input in skills\/flake\.nix/);
    await click(button(dialog, "Uninstall")!);
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));

    assert.deepEqual(requests.slice(1), [
      "POST /api/knowledge/skills/tracker/uninstall/preview",
      "POST /api/knowledge/skills/previews/preview-1/commit",
    ]);
    assert.equal(left, true);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

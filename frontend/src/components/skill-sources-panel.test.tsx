import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { click, flushReact, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";
import type { KnowledgeSkillsConfig, KnowledgeSkillSources } from "@/lib/api";

import { groupSkills, SkillSourcesPanel } from "./skill-sources-panel";

const SERVER = "https://carapace.example.test";

const checked: KnowledgeSkillSources = {
  checked_at: "2026-11-21T08:00:00Z",
  checking: false,
  check_error: null,
  config_error: null,
  skills_error: null,
  skills: [
    {
      name: "tracker",
      path: null,
      origin: "github:someone/tools/stable?dir=skills/tracker",
      origin_link: {
        url: `https://github.com/someone/tools/tree/${"a".repeat(40)}/skills/tracker`,
        label: "github.com/someone/tools",
        dir: "skills/tracker",
        ref: "stable",
      },
      source: { label: "github.com/someone/tools", url: "https://github.com/someone/tools" },
      locked_rev: "a".repeat(40),
      locked_at: "2026-11-01T00:00:00Z",
      update: { state: "available", available_rev: "b".repeat(40), available_at: "2026-11-20T00:00:00Z", detail: "" },
      overridden: true,
      icon: "lucide:list-checks",
      description: "Track parcels.",
    },
    {
      name: "notes",
      path: "skills/notes",
      origin: "./notes",
      origin_link: null,
      source: null,
      locked_rev: null,
      locked_at: null,
      update: {
        state: "outdated",
        available_rev: null,
        available_at: null,
        detail: "Its inputs changed: run `nix flake update notes --flake ./skills` and commit skills/flake.lock.",
      },
      overridden: false,
      icon: "📝",
      description: "Take notes.",
    },
    {
      name: "archive",
      path: null,
      origin: "https://example.com/archive.tar.gz",
      origin_link: null,
      source: { label: "https://example.com/archive.tar.gz", url: null },
      locked_rev: null,
      locked_at: "2026-11-02T00:00:00Z",
      update: { state: "current", available_rev: null, available_at: null, detail: "" },
      overridden: false,
      icon: null,
      description: null,
    },
  ],
};

const noConfig: KnowledgeSkillsConfig = { base: "", skills: [] };

/** Serves the list from *list*, and each update POST from *onUpdate*; records the requests, an update with its names. */
function serve(list: () => KnowledgeSkillSources, onUpdate: (names: string[]) => Promise<Response>, requests: string[], config = noConfig) {
  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const path = new URL(String(input)).pathname;
    if (path.endsWith("/config")) return Response.json(config);
    if (method === "POST" && path.endsWith("/skills/updates/apply")) {
      const { names } = JSON.parse(String(init?.body)) as { names: string[] };
      requests.push(`${method} ${path} ${names.join(",")}`);
      return onUpdate(names);
    }
    requests.push(`${method} ${path}`);
    if (method === "POST") return Response.json({ ...list(), checking: true });
    return Response.json(list());
  }) as typeof fetch;
}

async function renderPanel() {
  const view = await renderReact(
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      <SkillSourcesPanel server={SERVER} />
    </NextIntlClientProvider>,
  );
  await flushReact();
  return view;
}

const rowOf = (container: HTMLElement, name: string) =>
  Array.from(container.querySelectorAll("li")).find((row) => row.querySelector("button[aria-expanded] .font-medium")?.textContent === name)!;
const header = (container: HTMLElement, name: string) => rowOf(container, name).querySelector<HTMLButtonElement>("button[aria-expanded]")!;
const settle = () => runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));

test("a collapsed row is the name, the description and its state as icons; opening it shows origin, lock and verdict", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  globalThis.fetch = serve(() => checked, () => Promise.reject(new Error("unexpected")), requests);
  try {
    const view = await renderPanel();
    const tracker = rowOf(view.container, "tracker");
    assert.equal(header(view.container, "tracker").getAttribute("aria-expanded"), "false");
    assert.match(tracker.textContent ?? "", /Track parcels\./);
    // The state says itself in tooltips only, nothing of the origin before the row opens.
    assert.ok(tracker.querySelector('[role="img"][aria-label="Update available"]'));
    assert.ok(rowOf(view.container, "notes").querySelector('[role="img"][aria-label^="Lock outdated: Its inputs changed"]'));
    assert.doesNotMatch(tracker.textContent ?? "", /github/);
    // The name is no link: Details is.
    assert.equal(view.container.querySelector('a[href^="/skills"]'), null);
    // The skill's icon before its name; a skill without one shows the skill page's puzzle.
    assert.equal(rowOf(view.container, "notes").querySelector('button span[aria-hidden="true"]')?.textContent, "📝");
    assert.equal(rowOf(view.container, "archive").querySelector('button span[aria-hidden="true"]'), null);
    assert.ok(rowOf(view.container, "archive").querySelector("button svg.lucide-puzzle"), "the skill page's puzzle in its place");
    // An empty slot keeps the names in line.
    assert.equal(rowOf(view.container, "archive").querySelector("button .font-medium")?.previousElementSibling?.className.includes("w-4"), true);

    // Several rows open at once.
    await click(header(view.container, "tracker"));
    await click(header(view.container, "archive"));
    assert.equal(header(view.container, "tracker").getAttribute("aria-expanded"), "true");
    assert.equal(header(view.container, "archive").getAttribute("aria-expanded"), "true");

    // The heading names the repository, so the row links only the directory, the full reference at hand.
    const link = tracker.querySelector<HTMLAnchorElement>('a[href^="https://github.com"]');
    assert.equal(link?.textContent, "skills/tracker");
    assert.equal(link?.title, "github:someone/tools/stable?dir=skills/tracker");
    assert.doesNotMatch(tracker.textContent ?? "", /github\.com\/someone\/tools/);
    assert.match(tracker.textContent ?? "", /stable/);
    assert.match(tracker.textContent ?? "", /aaaaaaa/);
    assert.match(tracker.textContent ?? "", /Update availablebbbbbbb/);
    assert.match(tracker.textContent ?? "", /overridden/);
    assert.equal(tracker.querySelector<HTMLAnchorElement>('a[href="/skills?name=tracker"]')?.textContent, "Details →");
    // Without a known URL the reference shows as written; a tarball has no rev, so its lock date, not "local".
    const archive = rowOf(view.container, "archive");
    assert.match(archive.textContent ?? "", /https:\/\/example\.com\/archive\.tar\.gz/);
    assert.match(archive.textContent ?? "", /Nov 2, 2026/);
    assert.doesNotMatch(archive.textContent ?? "", /local/);

    await click(header(view.container, "tracker"));
    assert.equal(header(view.container, "tracker").getAttribute("aria-expanded"), "false");

    const check = Array.from(view.container.querySelectorAll("button")).find((b) => b.textContent?.trim() === "Check for updates")!;
    await click(check);
    await settle();
    assert.deepEqual(requests, ["GET /api/knowledge/skills", "POST /api/knowledge/skills/updates/check"]);
    assert.match(view.container.textContent ?? "", /Checking…/);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

// The label line, then the facts line under it.
const headings = (container: HTMLElement) =>
  Array.from(container.querySelectorAll("h3")).map((heading) => `${heading.textContent} | ${heading.nextElementSibling?.textContent}`);

test("skills group by repository, the local ones first, then by label; skills by name within", async () => {
  const skill = checked.skills[0];
  const tools = checked.skills[0].source;
  const groups = groupSkills([
    { ...skill, name: "zebra", source: { label: "gitlab.com/x/y", url: null } },
    { ...skill, name: "weather" },
    checked.skills[2],
    { ...skill, name: "alpha" },
    checked.skills[1],
  ]);
  assert.deepEqual(
    groups.map((group) => [group.source?.label ?? null, group.skills.map((listed) => listed.name)]),
    [
      [null, ["notes"]],
      ["github.com/someone/tools", ["alpha", "weather"]],
      ["gitlab.com/x/y", ["zebra"]],
      ["https://example.com/archive.tar.gz", ["archive"]],
    ],
  );
  assert.deepEqual(groups[1].source, tools);

  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = serve(() => checked, () => Promise.reject(new Error("unexpected")), []);
  try {
    const view = await renderPanel();
    assert.deepEqual(headings(view.container), [
      "Local | 1 skill",
      "github.com/someone/tools | 1 skill·1 update",
      "https://example.com/archive.tar.gz | 1 skill",
    ]);
    // A repository with a known page links its root; one without stays plain text.
    const repo = view.container.querySelector<HTMLAnchorElement>("h3 a");
    assert.equal(repo?.href, "https://github.com/someone/tools");
    assert.equal(view.container.querySelectorAll("h3 a").length, 1);
    // A folder for the local skills, a git folder for every repository, both decorative.
    const icons = Array.from(view.container.querySelectorAll('h3 svg[aria-hidden="true"]'));
    assert.deepEqual(
      icons.map((icon) => icon.classList.contains("lucide-folder-git-2")),
      [false, true, true],
    );
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

const twoUpdates: KnowledgeSkillSources = {
  ...checked,
  skills: [
    checked.skills[0],
    { ...checked.skills[0], name: "weather", origin: "github:someone/weather", description: "Forecasts.", overridden: false },
  ],
};

/** The list after *name*'s update landed: locked at the available commit, current. */
function updated(list: KnowledgeSkillSources, name: string): KnowledgeSkillSources {
  return {
    ...list,
    skills: list.skills.map((skill) =>
      skill.name !== name ? skill : {
        ...skill,
        locked_rev: skill.update!.available_rev,
        locked_at: skill.update!.available_at,
        update: { state: "current", available_rev: null, available_at: null, detail: "" },
      },
    ),
  };
}

test("an update shows its skill updated at once, in the collapsed header too, and leaves the other rows alone; the server's answer takes over", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  let answer: (response: Response) => void = () => {};
  globalThis.fetch = serve(() => twoUpdates, () => new Promise<Response>((resolve) => (answer = resolve)), requests);
  try {
    const view = await renderPanel();
    await click(header(view.container, "tracker"));
    await click(header(view.container, "weather"));
    const updateButton = (name: string) =>
      Array.from(rowOf(view.container, name).querySelectorAll("button")).find((b) => b.textContent?.trim() === "Update");
    assert.deepEqual(headings(view.container), ["github.com/someone/tools | 2 skills·2 updates"]);
    await click(updateButton("tracker")!);
    // The group's count follows the optimistic row.
    assert.deepEqual(headings(view.container), ["github.com/someone/tools | 2 skills·1 update"]);

    // Optimistic: current, locked at the commit it updates to, while the request is still out.
    const tracker = rowOf(view.container, "tracker");
    assert.match(tracker.textContent ?? "", /Up to date/);
    assert.match(tracker.textContent ?? "", /bbbbbbb/);
    assert.doesNotMatch(tracker.textContent ?? "", /aaaaaaa/);
    // The header looks done too: no update icon, like any current skill.
    assert.equal(header(view.container, "tracker").querySelector('[role="img"][aria-label^="Update"]'), null);
    // Scoped: the other skill keeps its own update and dot, its button waits for this update to finish.
    assert.equal(updateButton("weather")?.disabled, true);
    assert.ok(header(view.container, "weather").querySelector('[role="img"][aria-label="Update available"]'));

    answer(Response.json(updated(twoUpdates, "tracker")));
    await settle();
    assert.deepEqual(requests, ["GET /api/knowledge/skills", "POST /api/knowledge/skills/updates/apply tracker"]);
    assert.match(rowOf(view.container, "tracker").textContent ?? "", /Up to date/);
    assert.equal(updateButton("weather")?.disabled, false);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("an applied update shows Building… until the skill's new build is done, following the build meanwhile", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  let buildState: "succeeded" | "building" = "succeeded";
  const config = (): KnowledgeSkillsConfig => ({
    base: "",
    skills: [{ name: "tracker", enabled: true, state: buildState, detail: "", settings: [], credentials: [], stale_settings: [], stale_credentials: [] }],
  });
  const list = { ...checked, skills: [checked.skills[0]] };
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    requests.push(`${init?.method ?? "GET"} ${path}`);
    if (path.endsWith("/config")) return Response.json(config());
    if (path.endsWith("/skills/updates/apply")) {
      // The commit re-keys the skill: its new build starts with the push.
      buildState = "building";
      return Response.json(updated(list, "tracker"));
    }
    return Response.json(list);
  }) as typeof fetch;
  const flush = async () => {
    for (let i = 0; i < 5; i++) await flushReact();
  };
  try {
    const view = await renderPanel();
    await flush();
    await click(header(view.container, "tracker"));
    const tracker = () => rowOf(view.container, "tracker");
    await click(Array.from(tracker().querySelectorAll("button")).find((b) => b.textContent?.trim() === "Update")!);
    await flush();

    assert.match(tracker().textContent ?? "", /Building…/);
    assert.doesNotMatch(tracker().textContent ?? "", /Up to date|Update available/);
    assert.ok(header(view.container, "tracker").querySelector('[role="img"][aria-label="Building"]'));

    buildState = "succeeded";
    await runInAct(() => t.mock.timers.tick(2000));
    await flush();

    assert.match(tracker().textContent ?? "", /Up to date/);
    assert.doesNotMatch(tracker().textContent ?? "", /Building…/);
    assert.deepEqual(requests.filter((request) => request.endsWith("/config")).length, 3);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

const updateAllButtons = (container: HTMLElement) =>
  Array.from(container.querySelectorAll("button")).filter((b) => b.textContent?.trim() === "Update all");

test("update all takes a group's updates, or every update, in one request; meanwhile every update button waits", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  const list = { ...twoUpdates, skills: [...twoUpdates.skills, { ...checked.skills[0], name: "zebra", source: { label: "gitlab.com/x/y", url: null } }] };
  const answers: ((response: Response) => void)[] = [];
  globalThis.fetch = serve(() => list, () => new Promise<Response>((resolve) => answers.push(resolve)), requests);
  try {
    const view = await renderPanel();
    await click(header(view.container, "zebra"));
    // The global button first, then one per group with an update.
    assert.equal(updateAllButtons(view.container).length, 3);

    await click(updateAllButtons(view.container)[1]);
    assert.deepEqual(requests.at(-1), "POST /api/knowledge/skills/updates/apply tracker,weather");
    for (const name of ["tracker", "weather"]) {
      assert.equal(header(view.container, name).querySelector('[role="img"][aria-label="Update available"]'), null);
    }
    // The group's button is gone with its updates; the global one, zebra's group and row wait.
    assert.equal(updateAllButtons(view.container).length, 2);
    assert.ok(updateAllButtons(view.container).every((button) => button.disabled));
    const zebraUpdate = () => Array.from(rowOf(view.container, "zebra").querySelectorAll("button")).find((b) => b.textContent?.trim() === "Update");
    assert.equal(zebraUpdate()?.disabled, true);

    answers[0](Response.json(updated(updated(list, "tracker"), "weather")));
    await settle();
    assert.ok(updateAllButtons(view.container).every((button) => !button.disabled));
    assert.equal(zebraUpdate()?.disabled, false);

    await click(updateAllButtons(view.container)[0]);
    // Every update that is left, which is zebra's alone now.
    assert.deepEqual(requests.at(-1), "POST /api/knowledge/skills/updates/apply zebra");
    assert.equal(updateAllButtons(view.container).length, 0);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("while a check runs, no update is offered: the server would refuse it", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  globalThis.fetch = serve(() => ({ ...twoUpdates, checking: true }), async () => Response.json(twoUpdates), requests);
  try {
    const view = await renderPanel();
    await click(header(view.container, "tracker"));
    const update = Array.from(rowOf(view.container, "tracker").querySelectorAll("button")).find((b) => b.textContent?.trim() === "Update");

    assert.equal(update?.disabled, true);
    assert.ok(updateAllButtons(view.container).length > 0);
    assert.ok(updateAllButtons(view.container).every((button) => button.disabled));
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a refused update puts its row back as it was and shows the server's reason", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  globalThis.fetch = serve(
    () => checked,
    async () => Response.json({ detail: "skills/flake.lock changed in the meantime; nothing was committed" }, { status: 409 }),
    requests,
  );
  try {
    const view = await renderPanel();
    await click(header(view.container, "tracker"));
    const updates = Array.from(view.container.querySelectorAll("button")).filter((b) => b.textContent?.trim() === "Update");
    // Only tracker has an update; the outdated and current skills get no button.
    assert.equal(updates.length, 1);
    await click(updates[0]);
    await settle();

    assert.deepEqual(requests, ["GET /api/knowledge/skills", "POST /api/knowledge/skills/updates/apply tracker"]);
    assert.match(view.container.textContent ?? "", /changed in the meantime/);
    const tracker = rowOf(view.container, "tracker");
    assert.match(tracker.textContent ?? "", /Update availablebbbbbbb/);
    assert.match(tracker.textContent ?? "", /aaaaaaa/);
    assert.ok(Array.from(tracker.querySelectorAll("button")).some((b) => b.textContent?.trim() === "Update"));
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a skill missing a setting or a binding says so, and saving commits only what changed against config.json's version", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const puts: { path: string; body: unknown }[] = [];
  const config: KnowledgeSkillsConfig = {
    base: "c".repeat(40),
    skills: [
      {
        name: "tracker",
        enabled: true,
        state: "failed",
        detail: "error: skill tracker: no value for its setting DAYS; set it in skills/config.json",
        settings: [
          { name: "CITY", type: "str", description: "City", default: "Berlin", value: "Kiel", missing: false },
          { name: "DAYS", type: "int", description: "Days ahead", default: null, value: null, missing: true },
        ],
        credentials: [{ name: "API_KEY", type: "secret", description: "Weather API key", binding: null }],
        stale_settings: ["OLD_DAYS"],
        stale_credentials: ["OLD_TOKEN"],
      },
    ],
  };
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    if (init?.method === "PUT") {
      puts.push({ path, body: JSON.parse(String(init.body)) });
      return Response.json({ ...config, base: "d".repeat(40) });
    }
    if (path.endsWith("/credentials")) {
      return Response.json([
        { vault_path: "personal/weather", name: "Weather", description: "", backend: "personal", type: "login", username: null, host: null, folder: null },
      ]);
    }
    return Response.json(path.endsWith("/config") ? config : checked);
  }) as typeof fetch;

  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <SkillSourcesPanel server={SERVER} />
      </NextIntlClientProvider>,
    );
    await flushReact();
    const text = () => view.container.textContent ?? "";
    // Collapsed, what setup lacks is one warning icon with both gaps in its tooltip.
    assert.ok(view.container.querySelector('[role="img"][aria-label="Needs configuration · Credential not bound"]'));

    await click(header(view.container, "tracker"));
    assert.match(text(), /Needs configuration/);
    assert.match(text(), /Credential not bound/);
    // Nix's own word on the values, in the same table.
    assert.match(text(), /no value for its setting DAYS/);
    const days = view.container.querySelector<HTMLInputElement>("#skill-setting-DAYS");
    assert.ok(days);
    await setInputValue(days, "3");
    await flushReact();
    // The slot's picker searches the user's entries as one types.
    const apiKey = view.container.querySelector<HTMLInputElement>("#skill-credential-API_KEY");
    assert.ok(apiKey);
    await runInAct(() => apiKey.focus());
    await setInputValue(apiKey, "weather");
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 300)));
    const hit = view.container.querySelector('[role="option"]');
    assert.ok(hit);
    assert.match(hit.textContent ?? "", /Weather/);
    await click(hit);
    const save = Array.from(view.container.querySelectorAll("button")).find((b) => b.textContent?.trim() === "Save");
    assert.ok(save);
    await click(save);
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));

    assert.deepEqual(puts, [
      { path: "/api/knowledge/skills/tracker/config", body: {
          base: "c".repeat(40),
          enable: true,
          settings: { DAYS: 3, OLD_DAYS: null },
          credentials: { API_KEY: "personal/weather", OLD_TOKEN: null },
        },
      },
    ]);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a repo without a usable skills flake says why, with the fix", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const broken: KnowledgeSkillSources = {
    ...checked,
    skills: [],
    skills_error: "skills/flake.lock is missing. Run `nix flake lock ./skills` and commit it.",
  };
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    Response.json(new URL(String(input)).pathname.endsWith("/config") ? noConfig : broken)) as typeof fetch;

  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <SkillSourcesPanel server={SERVER} />
      </NextIntlClientProvider>,
    );
    await flushReact();
    assert.match(view.container.querySelector('[role="alert"]')?.textContent ?? "", /nix flake lock \.\/skills/);
    assert.equal(view.container.querySelector("ul"), null);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

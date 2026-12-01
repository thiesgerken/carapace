import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { click, flushReact, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";
import type { KnowledgeSkillSource, KnowledgeSkillSources, SkillInstallPreview } from "@/lib/api";

import { SkillSourcesPanel } from "./skill-sources-panel";

const SERVER = "https://carapace.example.test";

function source(name: string, fields: Partial<KnowledgeSkillSource> = {}): KnowledgeSkillSource {
  return {
    name,
    path: null,
    origin: `github:someone/${name}`,
    origin_link: null,
    source: { label: `github.com/someone/${name}`, url: null },
    locked_rev: "a".repeat(40),
    locked_at: null,
    update: null,
    overridden: false,
    icon: null,
    description: `The ${name} skill.`,
    ...fields,
  };
}

function listOf(...skills: KnowledgeSkillSource[]): KnowledgeSkillSources {
  return { checked_at: null, checking: false, check_error: null, config_error: null, skills_error: null, skills };
}

const before = listOf(source("tracker"), source("notes", { path: "skills/notes", origin: "./notes", source: null, locked_rev: null }));

const preview: SkillInstallPreview = {
  id: "preview-1",
  name: "weather",
  skill: {
    description: "Weather forecasts for a city.",
    icon: null,
    settings: { CITY: { type: "str", description: "The city", default: null }, UNITS: { type: "str", description: "", default: "metric" } },
    credentials: { WEATHER_TOKEN: { type: "secret", description: "An API token" } },
    commands: {
      forecast: {
        description: "The forecast",
        mcp: false,
        needs: { domains: ["api.weather.example"], credentials: ["WEATHER_TOKEN"], oauth: [], tunnels: [] },
        depends_on: [],
      },
      radar: { description: "The radar", mcp: true, needs: null, depends_on: ["CITY"] },
    },
  },
  skill_md: "# Weather\n\nRun `forecast <city>`.\n",
  missing_settings: ["CITY"],
};

type Answer = (body: unknown) => Response;

/** Answers the skill list with *list* and the routes in *answers* by "METHOD path"; records every other request. */
function serve(list: () => KnowledgeSkillSources, answers: Record<string, Answer>, requests: string[]) {
  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const path = new URL(String(input)).pathname;
    if (path.endsWith("/skills/config")) return Response.json({ base: "", skills: [] });
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    requests.push(`${method} ${path}${body ? ` ${JSON.stringify(body)}` : ""}`);
    const answer = answers[`${method} ${path}`];
    return answer ? answer(body) : Response.json(list());
  }) as typeof fetch;
}

function withDialogs() {
  // jsdom has no <dialog> modality.
  window.HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  window.HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.open = false;
    this.dispatchEvent(new window.Event("close"));
  };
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

const settle = () => runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));
const buttonIn = (container: Element, label: string) =>
  Array.from(container.querySelectorAll("button")).find((element) => element.textContent?.trim() === label);
const rowOf = (container: HTMLElement, name: string) =>
  Array.from(container.querySelectorAll("li")).find((row) => row.querySelector("button[aria-expanded] .font-medium")?.textContent === name);

test("installing from a GitHub URL previews the converted reference under its suggested name, then commits it", async () => {
  const restore = installDom();
  withDialogs();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  let list = before;
  globalThis.fetch = serve(
    () => list,
    {
      "POST /api/knowledge/skills/install/preview": () => Response.json(preview),
      "POST /api/knowledge/skills/previews/preview-1/commit": () => {
        list = listOf(...before.skills, source("weather", { description: "Weather forecasts for a city." }));
        return Response.json(list);
      },
    },
    requests,
  );
  try {
    const view = await renderPanel();
    await click(buttonIn(view.container, "Install skill")!);
    const dialog = view.container.querySelector("dialog")!;
    const [ref, name] = Array.from(dialog.querySelectorAll("input"));
    await setInputValue(ref, "https://github.com/alice/knowledge/tree/main/skills/weather");

    // The API takes flake references only: the field shows what it sends.
    assert.match(dialog.textContent ?? "", /Installs github:alice\/knowledge\?dir=skills\/weather/);
    assert.equal(name.value, "weather");
    await click(buttonIn(dialog, "Preview")!);
    await settle();

    const text = dialog.textContent ?? "";
    assert.match(text, /Weather forecasts for a city\./);
    assert.match(text, /reaches api\.weather\.example/);
    assert.match(text, /uses WEATHER_TOKEN/);
    assert.match(text, /what it reaches depends on CITY/);
    assert.match(text, /installed turned off until CITY has a value/);
    assert.match(text, /default "metric"/);
    assert.match(text, /Run forecast <city>\./);
    await click(buttonIn(dialog, "Install")!);
    await settle();

    assert.deepEqual(
      requests.filter((request) => request.startsWith("POST")),
      [
        `POST /api/knowledge/skills/install/preview {"ref":"github:alice/knowledge?dir=skills/weather","name":"weather"}`,
        "POST /api/knowledge/skills/previews/preview-1/commit",
      ],
    );
    assert.equal(view.container.querySelector("dialog"), null);
    // Installed off: its row opens on the settings form.
    assert.equal(rowOf(view.container, "weather")?.querySelector("button[aria-expanded]")?.getAttribute("aria-expanded"), "true");
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a failed dry run shows the end of the builder's log and installs nothing", async () => {
  const restore = installDom();
  withDialogs();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  const log = "error: cannot fetch github:alice/nothing\n       … while updating the flake input 'nothing'";
  globalThis.fetch = serve(
    () => before,
    { "POST /api/knowledge/skills/install/preview": () => Response.json({ detail: log }, { status: 422 }) },
    requests,
  );
  try {
    const view = await renderPanel();
    await click(buttonIn(view.container, "Install skill")!);
    const dialog = view.container.querySelector("dialog")!;
    await setInputValue(dialog.querySelector("input")!, "github:alice/nothing");
    await click(buttonIn(dialog, "Preview")!);
    await settle();

    assert.equal(dialog.querySelector('pre[role="alert"]')?.textContent, log);
    assert.equal(buttonIn(dialog, "Install"), undefined);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a skill from elsewhere is uninstalled after confirming what goes; a local one has no Uninstall", async () => {
  const restore = installDom();
  withDialogs();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  let list = before;
  globalThis.fetch = serve(
    () => list,
    {
      "POST /api/knowledge/skills/tracker/uninstall/preview": () =>
        Response.json({ id: "preview-2", name: "tracker", config_entry: true, directory: "skills/tracker" }),
      "POST /api/knowledge/skills/previews/preview-2/commit": () => {
        list = listOf(...before.skills.filter((skill) => skill.name !== "tracker"));
        return Response.json(list);
      },
    },
    requests,
  );
  try {
    const view = await renderPanel();
    await click(rowOf(view.container, "notes")!.querySelector("button[aria-expanded]")!);
    assert.equal(buttonIn(rowOf(view.container, "notes")!, "Uninstall"), undefined);

    await click(rowOf(view.container, "tracker")!.querySelector("button[aria-expanded]")!);
    await click(buttonIn(rowOf(view.container, "tracker")!, "Uninstall")!);
    await settle();
    const dialog = view.container.querySelector("dialog")!;
    assert.match(dialog.textContent ?? "", /its entry in skills\/config\.json/);
    assert.match(dialog.textContent ?? "", /skills\/tracker\/, its override's files/);
    await click(buttonIn(dialog, "Uninstall")!);
    await settle();

    assert.deepEqual(
      requests.filter((request) => request.startsWith("POST")),
      ["POST /api/knowledge/skills/tracker/uninstall/preview", "POST /api/knowledge/skills/previews/preview-2/commit"],
    );
    assert.equal(rowOf(view.container, "tracker"), undefined);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("an overridden skill's Uninstall says to remove the override first, without a dry run", async () => {
  const restore = installDom();
  withDialogs();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  globalThis.fetch = serve(() => listOf(source("tracker", { overridden: true })), {}, requests);
  try {
    const view = await renderPanel();
    await click(rowOf(view.container, "tracker")!.querySelector("button[aria-expanded]")!);
    await click(buttonIn(rowOf(view.container, "tracker")!, "Uninstall")!);
    await settle();
    const dialog = view.container.querySelector("dialog")!;

    assert.match(dialog.textContent ?? "", /Remove overrides\.tracker there first, then uninstall\./);
    assert.equal(buttonIn(dialog, "Uninstall"), undefined);
    assert.ok(buttonIn(dialog, "Close"));
    assert.deepEqual(requests.filter((request) => request.startsWith("POST")), []);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

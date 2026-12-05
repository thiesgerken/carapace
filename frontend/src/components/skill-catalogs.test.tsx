import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { click, flushReact, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";
import type { SkillCatalogs } from "@/lib/api";

import { SkillsView } from "./skills-view";

const SERVER = "https://carapace.example.test";
const CARAPACE = "github:thiesgerken/carapace?dir=src/carapace/assets/skills";
const ALICE = "github:alice/knowledge?dir=skills";

const catalogs: SkillCatalogs = {
  refreshing: false,
  catalogs_error: null,
  catalogs: [
    {
      ref: CARAPACE,
      label: CARAPACE,
      link: null,
      builtin: true,
      checked_at: "2026-12-01T08:00:00Z",
      error: "error: unable to download 'https://api.github.com/…': HTTP error 503",
      skills: [],
    },
    {
      ref: ALICE,
      label: "github.com/alice/knowledge",
      link: { url: "https://github.com/alice/knowledge/tree/4444444/skills", label: "github.com/alice/knowledge", dir: "skills", ref: null },
      builtin: false,
      checked_at: "2026-12-01T08:00:00Z",
      error: null,
      skills: [
        {
          name: "weather",
          description: "Forecasts for a city.",
          icon: "🌦️",
          error: "",
          install_ref: "github:alice/knowledge?dir=skills/weather",
          source: null,
          installed_as: null,
        },
        {
          name: "tracker",
          description: "Track parcels.",
          icon: null,
          error: "error: attribute 'mkSkill' missing",
          install_ref: "github:someone/tracker",
          source: "github.com/someone/tracker",
          installed_as: "parcels",
        },
      ],
    },
  ],
};

function serve(requests: string[]) {
  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const path = new URL(String(input)).pathname;
    if (path === "/api/knowledge/skills/catalogs" && method === "GET") return Response.json(catalogs);
    if (path === "/api/knowledge/skills") {
      return Response.json({ checked_at: null, checking: false, check_error: null, config_error: null, skills_error: null, skills: [] });
    }
    if (path === "/api/knowledge/skills/config") return Response.json({ base: "", skills: [] });
    const ref = new URL(String(input)).searchParams.get("ref");
    requests.push(`${method} ${path}${init?.body ? ` ${String(init.body)}` : ""}${ref ? ` ${ref}` : ""}`);
    return Response.json(catalogs);
  }) as typeof fetch;
}

async function renderDiscover() {
  const view = await renderReact(
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      <SkillsView server={SERVER} />
    </NextIntlClientProvider>,
  );
  await flushReact();
  const tab = Array.from(view.container.querySelectorAll('[role="tab"]')).find((element) => element.textContent === "Discover")!;
  await click(tab);
  await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));
  return view;
}

const buttonIn = (container: Element, label: string) =>
  Array.from(container.querySelectorAll("button")).find((element) => element.textContent?.trim() === label);
const group = (container: Element, label: string) => container.querySelector(`section[aria-label="${label}"]`)!;
const row = (container: Element, name: string) =>
  Array.from(container.querySelectorAll("li")).find((element) => element.querySelector(".font-medium")?.textContent === name)!;

test("Discover groups each catalog's skills, marks installed and broken ones, and says where a skill comes from", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = serve([]);
  try {
    const view = await renderDiscover();
    const builtin = group(view.container, CARAPACE);
    assert.match(builtin.textContent ?? "", /built in/);
    assert.match(builtin.querySelector("pre")?.textContent ?? "", /HTTP error 503/);
    assert.equal(buttonIn(builtin, "Remove"), undefined);

    const alice = group(view.container, "github.com/alice/knowledge");
    assert.ok(buttonIn(alice, "Remove"));
    assert.ok(buttonIn(row(alice, "weather"), "Install"));
    const tracker = row(alice, "tracker");
    assert.match(tracker.textContent ?? "", /from github\.com\/someone\/tracker/);
    assert.equal(tracker.querySelector('[title="Installed as parcels"]')?.textContent, "Installed");
    assert.ok(tracker.querySelector('[role="img"][aria-label="Does not evaluate"]'));

    await setInputValue(view.container.querySelector<HTMLInputElement>('input[aria-label^="Filter"]')!, "parcel");
    assert.equal(row(alice, "weather"), undefined);
    assert.ok(row(alice, "tracker"));
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a catalog's Install opens the install dialog on its reference and name", async () => {
  const restore = installDom();
  window.HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  const originalFetch = globalThis.fetch;
  globalThis.fetch = serve([]);
  try {
    const view = await renderDiscover();
    await click(buttonIn(row(view.container, "weather"), "Install")!);

    const [ref, name] = Array.from(view.container.querySelectorAll<HTMLInputElement>("dialog input"));
    assert.equal(ref.value, "github:alice/knowledge?dir=skills/weather");
    assert.equal(name.value, "weather");
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("adding the URL of a folder in a repository adds it as a catalog, and Remove takes one out", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  globalThis.fetch = serve(requests);
  try {
    const view = await renderDiscover();
    await setInputValue(view.container.querySelector<HTMLInputElement>('input[aria-label^="Add a catalog"]')!, "https://github.com/bob/knowledge/skills");
    assert.match(view.container.textContent ?? "", /Adds github:bob\/knowledge\?dir=skills/);
    await click(buttonIn(view.container, "Add")!);
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));
    await click(buttonIn(group(view.container, "github.com/alice/knowledge"), "Remove")!);
    await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));

    assert.deepEqual(requests, [
      'POST /api/knowledge/skills/catalogs {"ref":"github:bob/knowledge?dir=skills"}',
      `DELETE /api/knowledge/skills/catalogs ${ALICE}`,
    ]);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

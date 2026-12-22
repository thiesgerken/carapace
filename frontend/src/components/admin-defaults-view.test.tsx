import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { click, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";

import { AdminDefaultsView, defaultsFromDraft, type DefaultsDraft } from "./admin-defaults-view";

const draft: DefaultsDraft = {
  defaultModels: { agent: "proxy:large", sentinel: "proxy:small", title: "proxy:small", compaction: "", memory_low: "proxy:small", memory_high: "" },
  budget: { input_tokens: "", output_tokens: "0", cost_usd: "2,5", equivalent_cost_usd: "", tool_calls: "8", autonomous_tool_calls: "" },
  compaction: { keepTurns: "6", verbatimTurns: "0", toolFloor: "500" },
};

const defaults = {
  default_models: { agent: "proxy:large", sentinel: "proxy:small", title: "proxy:small", compaction: null, memory_low: "proxy:small", memory_high: null },
  default_budget: { input_tokens: null, output_tokens: null, cost_usd: "2.50", equivalent_cost_usd: null, tool_calls: 8, autonomous_tool_calls: null },
  compaction: { keep_turns: 6, verbatim_tool_turns: 0, tool_output_floor_tokens: 500 },
};

function translate(key: string, values?: Record<string, string | number>): string {
  return values ? `${key} ${Object.values(values).join(" ")}` : key;
}

test("defaultsFromDraft sends unset roles and limits as null", () => {
  assert.deepEqual(defaultsFromDraft(draft, translate), defaults);
});

test("defaultsFromDraft names the required role that is missing", () => {
  assert.throws(
    () => defaultsFromDraft({ ...draft, defaultModels: { ...draft.defaultModels, sentinel: "" } }, translate),
    /errors\.defaultRequired fields\.sentinel/,
  );
});

test("a rejected save shows the server's reason and keeps the edit", async () => {
  const cleanup = installDom();
  const originalFetch = globalThis.fetch;
  const saved: { url: string; body: unknown }[] = [];
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (init?.method === "PUT") {
      saved.push({ url, body: JSON.parse(String(init.body)) });
      return Response.json({ detail: "The title role uses 'proxy:small', which is disabled." }, { status: 422 });
    }
    return Response.json(url.endsWith("/models") ? { connections: [] } : defaults);
  };

  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
        <AdminDefaultsView server="https://carapace.example.test" token="" />
      </NextIntlClientProvider>,
    );
    try {
      // The form loads in a timer.
      await runInAct(() => new Promise((resolve) => setTimeout(resolve, 20)));
      const save = view.container.querySelector<HTMLButtonElement>("button[type=submit]");
      const keepTurns = Array.from(view.container.querySelectorAll("label"))
        .find((label) => label.textContent === english.platformSettings.compaction.keepTurns)
        ?.querySelector("input");
      assert.ok(save && keepTurns);
      assert.equal(save.disabled, true);

      await setInputValue(keepTurns, "3");
      assert.equal(save.disabled, false);
      await click(save);
      await runInAct(() => new Promise((resolve) => setTimeout(resolve, 20)));

      assert.deepEqual(saved, [{
        url: "https://carapace.example.test/api/admin/platform/defaults",
        body: { ...defaults, compaction: { ...defaults.compaction, keep_turns: 3 } },
      }]);
      assert.equal(view.container.querySelector("[role=status]")?.textContent, "The title role uses 'proxy:small', which is disabled.");
      assert.equal(keepTurns.value, "3");
    } finally {
      await view.unmount();
    }
  } finally {
    globalThis.fetch = originalFetch;
    cleanup();
  }
});

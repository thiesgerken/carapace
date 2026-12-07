import assert from "node:assert/strict";
import test from "node:test";
import type { ReactNode } from "react";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { automation, run } from "../../test/automation-fixtures";
import { installDom, renderReact } from "../../test/react-test-utils";
import type { Automation } from "@/lib/types";
import { AutomationsOverview } from "./automations-overview";
import { LocaleProvider } from "./locale-provider";

function intl(node: ReactNode) {
  return (
    <LocaleProvider>
      <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
        {node}
      </NextIntlClientProvider>
    </LocaleProvider>
  );
}

const overview = (automations: Automation[] | null) =>
  intl(<AutomationsOverview server="" token="t" automations={automations} loadError={null} onChanged={() => {}} />);

test("without automations the page offers one action: create the first", async () => {
  const restore = installDom();
  try {
    const view = await renderReact(overview([]));
    const links = Array.from(view.container.querySelectorAll("a"), (link) => [link.textContent, link.getAttribute("href")]);
    assert.deepEqual(links, [["Create the first automation", "/automations?new"]]);
    assert.equal(view.container.querySelectorAll("article").length, 0);
    await view.unmount();
  } finally {
    restore();
  }
});

test("the header counts the automations, the active ones and those running now", async () => {
  const restore = installDom();
  try {
    const view = await renderReact(overview([
      automation({ id: "a", name: "A", summary: { ...automation().summary, recent_runs: [run("r1", "running", 1, "a")] } }),
      automation({ id: "b", name: "B" }),
      automation({ id: "c", name: "C", enabled: false }),
    ]));
    assert.ok(view.container.textContent!.includes("3 automations · 2 active · 1 running now"));
    assert.equal(view.container.querySelectorAll("article").length, 3);
    await view.unmount();
  } finally {
    restore();
  }
});

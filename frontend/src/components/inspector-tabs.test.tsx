import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import german from "../../messages/de.json";
import { INSPECTOR_TABS, type InspectorTab, shownInspectorTab, visibleInspectorTabs } from "../lib/inspector-tabs";
import { click, installDom, renderReact } from "../../test/react-test-utils";
import { InspectorTabs } from "./inspector-tabs";

test("the inspector tabs mark the selected tab and report clicks, in both locales", async () => {
  const restore = installDom();
  try {
    for (const [locale, messages, labels] of [
      ["en", english, ["Session", "Usage", "Environment", "Content"]],
      ["de", german, ["Session", "Nutzung", "Umgebung", "Inhalte"]],
    ] as const) {
      const picked: InspectorTab[] = [];
      const view = await renderReact(
        <NextIntlClientProvider locale={locale} messages={messages} timeZone="UTC">
          <InspectorTabs tabs={INSPECTOR_TABS} value="usage" onChange={(tab) => picked.push(tab)} />
        </NextIntlClientProvider>,
      );
      const tabs = Array.from(view.container.querySelectorAll('[role="tab"]'));
      assert.deepEqual(tabs.map((tab) => tab.textContent), labels);
      assert.deepEqual(tabs.map((tab) => tab.getAttribute("aria-selected")), ["false", "true", "false", "false"]);
      assert.deepEqual(tabs.map((tab) => tab.getAttribute("tabindex")), ["-1", "0", "-1", "-1"]);

      await click(tabs[3]);
      assert.deepEqual(picked, ["content"]);
      await view.unmount();
    }
  } finally {
    restore();
  }
});

test("without content the inspector hides its Content tab and shows Session in its place", async () => {
  const restore = installDom();
  try {
    const visible = visibleInspectorTabs(false);
    assert.deepEqual(visible, ["session", "usage", "environment"]);
    assert.deepEqual(visibleInspectorTabs(true), INSPECTOR_TABS);
    assert.equal(shownInspectorTab("content", visible), "session");
    assert.equal(shownInspectorTab("usage", visible), "usage");
    assert.equal(shownInspectorTab("content", INSPECTOR_TABS), "content");

    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
        <InspectorTabs tabs={visible} value={shownInspectorTab("content", visible)} onChange={() => {}} />
      </NextIntlClientProvider>,
    );
    const tabs = Array.from(view.container.querySelectorAll('[role="tab"]'));
    assert.deepEqual(tabs.map((tab) => tab.textContent), ["Session", "Usage", "Environment"]);
    assert.deepEqual(tabs.map((tab) => tab.getAttribute("aria-selected")), ["true", "false", "false"]);
    await view.unmount();
  } finally {
    restore();
  }
});

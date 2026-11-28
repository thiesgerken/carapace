import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { installDom, renderReact } from "../../test/react-test-utils";

import { SkillHint } from "./knowledge-view";

async function renderHint(path: string, skill: string | null) {
  return renderReact(
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      <SkillHint listing={{ path, skill }} />
    </NextIntlClientProvider>,
  );
}

test("skills/ points to the skill list", async () => {
  const restore = installDom();
  try {
    const view = await renderHint("skills", null);
    assert.equal(view.container.querySelector("a")?.getAttribute("href"), "/skills");
    await view.unmount();
  } finally {
    restore();
  }
});

test("a listed skill's directory points to the page of the skill it belongs to", async () => {
  const restore = installDom();
  try {
    // Named by its attribute in skills/flake.nix, not by the directory.
    const view = await renderHint("skills/weather", "forecast");
    assert.equal(view.container.querySelector("a")?.getAttribute("href"), "/skills?name=forecast");
    assert.match(view.container.textContent ?? "", /skill forecast/);
    await view.unmount();
  } finally {
    restore();
  }
});

test("any other directory has no hint", async () => {
  const restore = installDom();
  try {
    const view = await renderHint("skills/private-search", null);
    assert.equal(view.container.innerHTML, "");
    await view.unmount();
  } finally {
    restore();
  }
});

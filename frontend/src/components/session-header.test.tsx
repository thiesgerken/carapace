import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { click, installDom, renderReact } from "../../test/react-test-utils";

import { OpenSidebarProvider } from "./app-shell-context";
import { OwnerBadge } from "./owner-badge";
import { SessionHeader, showsSessionHeader } from "./session-header";

test("inside the app chrome the header starts with a phone-only button that opens the sidebar", async () => {
  const restore = installDom();
  let opened = 0;
  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <OpenSidebarProvider value={() => opened++}>
          <SessionHeader sessionId="s1" title="🥞 Pancakes" />
        </OpenSidebarProvider>
      </NextIntlClientProvider>,
    );
    const button = view.container.querySelector("button");
    assert.equal(button?.getAttribute("aria-label"), "Open navigation");
    assert.match(button?.className ?? "", /\bmd:hidden\b/);
    await click(button!);
    assert.equal(opened, 1);
    await view.unmount();
  } finally {
    restore();
  }
});

test("outside the app chrome the header has no sidebar button", async () => {
  const restore = installDom();
  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <SessionHeader sessionId="s1" title={null} />
      </NextIntlClientProvider>,
    );
    assert.equal(view.container.querySelector("button"), null);
    assert.match(view.container.textContent ?? "", /s1/);
    await view.unmount();
  } finally {
    restore();
  }
});

test("the owner badge after the title opens its automation", async () => {
  const restore = installDom();
  const opened: string[] = [];
  try {
    const owner = { kind: "automation", id: "digest", name: "Daily digest", icon: null } as const;
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <SessionHeader sessionId="s1" title="Monday" badge={<OwnerBadge owner={owner} onOpen={(id) => opened.push(id)} />} />
      </NextIntlClientProvider>,
    );
    const badge = view.container.querySelector("button")!;
    assert.equal(badge.textContent, "Daily digest");
    await click(badge);
    assert.deepEqual(opened, ["digest"]);
    await view.unmount();
  } finally {
    restore();
  }
});

test("only a page with an actual session shows the header instead of the app bar", () => {
  assert.equal(showsSessionHeader("/", "s1"), true);
  // `/?session=` renders the home view, which has no header: the app bar must stay.
  assert.equal(showsSessionHeader("/", ""), false);
  assert.equal(showsSessionHeader("/", null), false);
  assert.equal(showsSessionHeader("/knowledge", "s1"), false);
  assert.equal(showsSessionHeader(null, "s1"), false);
});

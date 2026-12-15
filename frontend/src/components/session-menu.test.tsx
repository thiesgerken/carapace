import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { click, dispatchDocumentEvent, installDom, renderReact, runInAct } from "../../test/react-test-utils";
import { SessionArchiveButton, SessionMenu, SessionRowMenu, sessionMove } from "./session-menu";

function renderMenu(overrides: Partial<Parameters<typeof SessionMenu>[0]> = {}, calls: string[] = []) {
  return renderReact(
    <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
      <SessionMenu
        sessionId="s 1"
        pinned={false}
        favorite={true}
        attributesDisabled={false}
        deleteDisabled={false}
        busy={false}
        onTogglePinned={() => calls.push("pin")}
        onToggleFavorite={() => calls.push("favorite")}
        move={{ inBackground: false, onMove: () => calls.push("move") }}
        onDelete={() => calls.push("delete")}
        {...overrides}
      />
    </NextIntlClientProvider>,
  );
}

const items = (container: Element) => Array.from(container.querySelectorAll('[role="menuitem"]'), (item) => item.textContent);

test("the session menu lists labelled actions with delete last and closes after one, archive has its own button", async () => {
  const restore = installDom();
  try {
    const calls: string[] = [];
    const view = await renderMenu({}, calls);
    assert.deepEqual(items(view.container), []);

    await click(view.container.querySelector('button[aria-haspopup="menu"]')!);
    assert.deepEqual(items(view.container), ["Pin", "Remove favorite", "Move to background", "Debug view", "Copy ID", "Delete"]);
    assert.equal(view.container.querySelector('a[role="menuitem"]')?.getAttribute("href"), "/?session=s%201&view=debug");

    await click(Array.from(view.container.querySelectorAll('[role="menuitem"]')).at(-1)!);
    assert.deepEqual(calls, ["delete"]);
    assert.deepEqual(items(view.container), []);
    await view.unmount();
  } finally {
    restore();
  }
});

test("the session menu closes on Escape", async () => {
  const restore = installDom();
  try {
    const view = await renderMenu({ pinned: true });
    await click(view.container.querySelector('button[aria-haspopup="menu"]')!);
    assert.deepEqual(items(view.container), ["Unpin", "Remove favorite", "Move to background", "Debug view", "Copy ID", "Delete"]);

    await dispatchDocumentEvent(new window.KeyboardEvent("keydown", { key: "Escape" }));
    assert.deepEqual(items(view.container), []);
    await view.unmount();
  } finally {
    restore();
  }
});

test("the session menu trigger spins while an action from it runs", async () => {
  const restore = installDom();
  try {
    for (const busy of [false, true]) {
      const view = await renderMenu({ busy });
      assert.equal(view.container.querySelector('button[aria-haspopup="menu"] .animate-spin') !== null, busy);
      await view.unmount();
    }
  } finally {
    restore();
  }
});

test("the session menu copies the session id", async () => {
  const restore = installDom();
  const copied: string[] = [];
  Object.defineProperty(window.navigator, "clipboard", {
    configurable: true,
    value: { writeText: async (text: string) => void copied.push(text) },
  });
  try {
    const view = await renderMenu();
    await click(view.container.querySelector('button[aria-haspopup="menu"]')!);
    const copy = Array.from(view.container.querySelectorAll('[role="menuitem"]')).find((item) => item.textContent === "Copy ID");
    await click(copy!);
    assert.deepEqual(copied, ["s 1"]);
    assert.deepEqual(items(view.container), []);
    await view.unmount();
  } finally {
    restore();
  }
});

test("a sidebar row's menu offers the attribute actions and delete, and its clicks never open the row", async () => {
  const restore = installDom();
  try {
    const calls: string[] = [];
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
        <div onClick={() => calls.push("row")}>
          <SessionRowMenu
            className=""
            pinned={true}
            favorite={false}
            archived={false}
            canArchive={true}
            attributesDisabled={false}
            onTogglePinned={() => calls.push("pin")}
            onToggleFavorite={() => calls.push("favorite")}
            onToggleArchived={() => calls.push("archive")}
            move={{ inBackground: true, onMove: () => calls.push("move") }}
            onDelete={(event) => calls.push(event.shiftKey ? "delete+shift" : "delete")}
          />
        </div>
      </NextIntlClientProvider>,
    );
    const trigger = view.container.querySelector('button[aria-haspopup="menu"]')!;
    const menuItem = (label: string) => Array.from(view.container.querySelectorAll('[role="menuitem"]')).find((item) => item.textContent === label)!;

    await click(trigger);
    assert.deepEqual(items(view.container), ["Unpin", "Favorite", "Archive", "Bring to foreground", "Delete"]);
    assert.ok(view.container.querySelector("[data-open]"), "the open menu keeps its button revealed");

    await click(menuItem("Archive"));
    assert.deepEqual(items(view.container), []);

    await click(trigger);
    await click(menuItem("Bring to foreground"));
    assert.deepEqual(items(view.container), []);

    await click(trigger);
    await runInAct(() => {
      menuItem("Delete").dispatchEvent(new window.MouseEvent("click", { bubbles: true, shiftKey: true }));
    });
    assert.deepEqual(calls, ["archive", "move", "delete+shift"]);
    await view.unmount();
  } finally {
    restore();
  }
});

test("the move entry is offered for live sessions in both directions and never for archived ones", () => {
  const attributes = { private: false, archived: false, pinned: false, favorite: false, unattended: false, ask_mode: false, yolo_mode: false };
  const onMove = () => {};
  assert.deepEqual(sessionMove({ visibility: "foreground", attributes }, onMove), { inBackground: false, onMove });
  assert.deepEqual(sessionMove({ visibility: "background", attributes }, onMove), { inBackground: true, onMove });
  assert.equal(sessionMove({ visibility: "foreground", attributes: { ...attributes, archived: true } }, onMove), null);
});

function renderArchiveButton(overrides: Partial<Parameters<typeof SessionArchiveButton>[0]> = {}, calls: string[] = []) {
  return renderReact(
    <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
      <SessionArchiveButton
        archived={false}
        canArchive={true}
        onToggleArchived={() => calls.push("archive")}
        disabled={false}
        disabledReason={null}
        {...overrides}
      />
    </NextIntlClientProvider>,
  );
}

test("the header's archive button archives, restores, waits for a running turn and hides on an empty session", async () => {
  const restore = installDom();
  try {
    const calls: string[] = [];
    const button = (container: Element) => container.querySelector("button");

    let view = await renderArchiveButton({}, calls);
    assert.equal(button(view.container)?.getAttribute("aria-label"), "Archive");
    await click(button(view.container)!);
    assert.deepEqual(calls, ["archive"]);
    await view.unmount();

    view = await renderArchiveButton({ archived: true, canArchive: false });
    assert.equal(button(view.container)?.getAttribute("aria-label"), "Unarchive");
    await view.unmount();

    view = await renderArchiveButton({ disabledReason: "Wait" });
    assert.equal(button(view.container)?.disabled, true);
    assert.equal(button(view.container)?.title, "Wait");
    await view.unmount();

    view = await renderArchiveButton({ canArchive: false });
    assert.equal(button(view.container), null);
    await view.unmount();
  } finally {
    restore();
  }
});

import assert from "node:assert/strict";
import test from "node:test";
import { useState } from "react";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { flushReact, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";
import type { CredentialEntry } from "@/lib/api";

import { CredentialPicker } from "./credential-picker";

const SERVER = "https://carapace.example.test";

const login: CredentialEntry = {
  vault_path: "personal/login-id",
  name: "Google",
  description: "",
  backend: "personal",
  type: "login",
  username: "alice@example.com",
  host: "accounts.google.com",
  folder: "Work",
};
const note: CredentialEntry = {
  vault_path: "personal/note-id",
  name: "Google OAuth",
  description: "",
  backend: "personal",
  type: "secure_note",
  username: null,
  host: null,
  folder: null,
};

/** Answers searches with *hits* and lookups from *known*, recording every request. */
function fakeServer(hits: CredentialEntry[], known: CredentialEntry[] = []): { requests: string[]; restore: () => void } {
  const originalFetch = globalThis.fetch;
  const requests: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input));
    requests.push(`${url.pathname}${url.search}`);
    if (url.pathname === "/api/knowledge/credentials") return Response.json(hits);
    const path = url.pathname.replace("/api/knowledge/credentials/", "");
    const entry = known.find((candidate) => candidate.vault_path === path);
    return entry ? Response.json(entry) : Response.json({ detail: `No credential ${path} in your backends` }, { status: 404 });
  }) as typeof fetch;
  return { requests, restore: () => (globalThis.fetch = originalFetch) };
}

function Harness({ initial, changes }: { initial: string | null; changes: string[] }) {
  const [value, setValue] = useState(initial);
  return (
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      <CredentialPicker
        id="picker"
        server={SERVER}
        value={value}
        onChange={(next) => {
          changes.push(next);
          setValue(next);
        }}
      />
    </NextIntlClientProvider>
  );
}

async function render(initial: string | null) {
  const changes: string[] = [];
  const view = await renderReact(<Harness initial={initial} changes={changes} />);
  await flushReact();
  const input = view.container.querySelector<HTMLInputElement>("#picker");
  assert.ok(input);
  return { view, input, changes, text: () => view.container.textContent ?? "" };
}

/** Presses *key* in *input*; false when the picker prevented the browser's own handling. */
async function press(input: HTMLInputElement, key: string): Promise<boolean> {
  let notPrevented = true;
  await runInAct(() => {
    notPrevented = input.dispatchEvent(new window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  });
  return notPrevented;
}

async function type(input: HTMLInputElement, text: string): Promise<void> {
  await runInAct(() => input.focus());
  await setInputValue(input, text);
  // Past the debounce, and the answer rendered.
  await runInAct(() => new Promise((resolve) => setTimeout(resolve, 300)));
  await flushReact();
}

test("the picker searches the server from two characters on and binds a hit by keyboard", async () => {
  const restore = installDom();
  const server = fakeServer([note, login]);
  try {
    const { view, input, changes, text } = await render(null);

    await type(input, "g");
    assert.deepEqual(server.requests, []);
    assert.match(text(), /Type at least 2 characters/);

    await type(input, "goo");
    assert.deepEqual(server.requests, ["/api/knowledge/credentials?q=goo"]);
    assert.equal(input.getAttribute("aria-expanded"), "true");
    const options = Array.from(view.container.querySelectorAll('[role="listbox"] [role="option"]'));
    assert.equal(options.length, 2);
    for (const detail of ["Google OAuth", "Secure note", "alice@example.com", "accounts.google.com", "Work", "Login", "personal"]) {
      assert.match(text(), new RegExp(detail));
    }

    await press(input, "ArrowDown");
    await press(input, "ArrowDown");
    await press(input, "ArrowUp");
    await press(input, "ArrowUp");
    assert.equal(input.getAttribute("aria-activedescendant"), options[1].id);
    assert.equal(options[1].getAttribute("aria-selected"), "true");

    await press(input, "Enter");
    await flushReact();
    assert.deepEqual(changes, ["personal/login-id"]);
    assert.equal(input.getAttribute("aria-expanded"), "false");
    assert.equal(view.container.querySelector('[role="listbox"]'), null);
    // The pick is known already: no lookup for its name.
    assert.equal(server.requests.length, 1);
    assert.equal(input.value, "Google (alice@example.com)");
    assert.match(text(), /personal\/login-id/);
    assert.doesNotMatch(text(), /not a login/);
    await view.unmount();
  } finally {
    server.restore();
    restore();
  }
});

test("escape closes the list and keeps the binding, also against the search input's own clearing", async () => {
  const restore = installDom();
  const server = fakeServer([login], [login]);
  try {
    const { view, input, changes } = await render("personal/login-id");
    // A search input, which password managers do not take for a login field.
    assert.equal(input.type, "search");
    assert.equal(input.getAttribute("role"), "combobox");

    await type(input, "goo");
    await press(input, "ArrowDown");
    assert.equal(await press(input, "Escape"), false);
    assert.equal(input.getAttribute("aria-expanded"), "false");
    // A second Escape, with the list closed, must not let the browser clear the field and reopen it.
    assert.equal(await press(input, "Escape"), false);

    assert.equal(view.container.querySelector('[role="listbox"]'), null);
    assert.deepEqual(changes, []);
    assert.equal(input.value, "Google (alice@example.com)");
    await view.unmount();
  } finally {
    server.restore();
    restore();
  }
});

test("a bound slot shows its entry's name, looked up by its path", async () => {
  const restore = installDom();
  const server = fakeServer([], [login]);
  try {
    const { view, input, text } = await render("personal/login-id");

    assert.deepEqual(server.requests, ["/api/knowledge/credentials/personal/login-id"]);
    assert.equal(input.value, "Google (alice@example.com)");
    assert.match(text(), /personal\/login-id/);
    assert.doesNotMatch(text(), /not a login/);
    await view.unmount();
  } finally {
    server.restore();
    restore();
  }
});

test("a slot bound to an entry of another type warns that it needs a login, and stays bound", async () => {
  const restore = installDom();
  const server = fakeServer([], [note]);
  try {
    const { view, input, changes, text } = await render("personal/note-id");

    assert.equal(input.value, "Google OAuth");
    assert.match(text(), /Secure note, not a login/);
    assert.deepEqual(changes, []);
    await view.unmount();
  } finally {
    server.restore();
    restore();
  }
});

test("a path that does not resolve shows as it is, with a warning, and stays bound", async () => {
  const restore = installDom();
  const server = fakeServer([]);
  try {
    const { view, input, changes, text } = await render("personal/gone");

    assert.equal(input.value, "personal/gone");
    assert.match(text(), /Not found in your password manager/);
    assert.deepEqual(changes, []);
    await view.unmount();
  } finally {
    server.restore();
    restore();
  }
});

test("a typed vault path can be bound as it is", async () => {
  const restore = installDom();
  const server = fakeServer([]);
  try {
    const { view, input, changes, text } = await render(null);

    await type(input, "other/abc");
    assert.match(text(), /No matching entries/);
    assert.match(text(), /Bind this vault path/);
    await press(input, "ArrowDown");
    await press(input, "Enter");
    await flushReact();

    assert.deepEqual(changes, ["other/abc"]);
    assert.equal(server.requests.at(-1), "/api/knowledge/credentials/other/abc");
    assert.equal(input.value, "other/abc");
    await view.unmount();
  } finally {
    server.restore();
    restore();
  }
});

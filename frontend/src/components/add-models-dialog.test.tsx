import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { click, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";
import { matchesQuery, type OfferedModel } from "@/lib/model-catalog";

import { AddModelsDialog } from "./add-models-dialog";

const unknown: OfferedModel = { name: "self-hosted", kind: null, context_window: null, vision: null, tools: null, thinking: null, thinking_optional: null, thinking_efforts: null, price: null, estimated_price: null };
const flash: OfferedModel = { ...unknown, name: "gemini/gemini-3.5-flash", kind: "chat", context_window: 1_048_576, vision: true, tools: true, thinking: false };
const small: OfferedModel = { ...flash, name: "small-chat", context_window: 32_768 };
const embedding: OfferedModel = { ...unknown, name: "gemini/embedding", kind: "embedding", context_window: 2048 };

async function renderDialog(onAdd: (names: string[]) => Promise<void>, catalog = [flash, small, embedding, unknown], added = new Set<string>(), subscription = false) {
  const restore = installDom();
  // jsdom has no modal dialogs.
  window.HTMLDialogElement.prototype.showModal = function showModal() { this.open = true; };
  window.HTMLDialogElement.prototype.close = function close() {
    this.open = false;
    this.dispatchEvent(new window.Event("close"));
  };
  let closed = 0;
  const view = await renderReact(
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      <AddModelsDialog loadError={null} connectionName="LiteLLM proxy" subscription={subscription} catalog={catalog} addedNames={added} onAdd={onAdd} onClose={() => { closed += 1; }} />
    </NextIntlClientProvider>,
  );
  const rows = () => Array.from(view.container.querySelectorAll("li"));
  const button = (text: string) => Array.from(view.container.querySelectorAll("button")).find((element) => element.textContent?.startsWith(text))!;
  return {
    closed: () => closed,
    names: () => rows().map((row) => row.querySelector("[title]")?.getAttribute("title")),
    row: (name: string) => rows().find((row) => row.querySelector(`[title="${name}"]`))!,
    checkbox: (name: string) => rows().find((row) => row.querySelector(`[title="${name}"]`))!.querySelector("input")!,
    button,
    input: (selector: string) => view.container.querySelector<HTMLInputElement>(selector)!,
    count: (selector: string) => view.container.querySelectorAll(selector).length,
    text: () => view.container.textContent ?? "",
    alert: () => view.container.querySelector("[role=alert]")?.textContent,
    async submit() {
      await click(button("Add "));
      await runInAct(() => new Promise((resolve) => setTimeout(resolve, 0)));
    },
    async cleanup() {
      await view.unmount();
      restore();
    },
  };
}

test("models that can't chat are hidden until All, unknown ones are not", async () => {
  const dialog = await renderDialog(async () => {});
  try {
    assert.deepEqual(dialog.names(), [flash.name, small.name, unknown.name]);
    assert.match(dialog.row(unknown.name).textContent ?? "", /Kind unknown.*Context unknown.*Vision unknown/);
    assert.match(dialog.row(flash.name).textContent ?? "", /Context 1M.*Vision yes.*Thinking no/);
    assert.ok(dialog.button("Chat and unknown · 3"));
    await click(dialog.button("All · 4"));
    assert.deepEqual(dialog.names(), [flash.name, small.name, embedding.name, unknown.name]);
  } finally {
    await dialog.cleanup();
  }
});

test("the filter is only there if it changes the list, whatever the search shows", async () => {
  const without = await renderDialog(async () => {}, [flash, unknown]);
  try {
    assert.equal(without.count("[role=group]"), 0);
  } finally {
    await without.cleanup();
  }
  const withOther = await renderDialog(async () => {}, [flash, unknown, embedding]);
  try {
    assert.equal(withOther.count("[role=group]"), 1);
    await setInputValue(withOther.input("input[type=search]"), "flash");
    assert.deepEqual(withOther.names(), [flash.name]);
    assert.equal(withOther.count("[role=group]"), 1);
  } finally {
    await withOther.cleanup();
  }
});

test("picks survive a search", async () => {
  const added: string[][] = [];
  const dialog = await renderDialog(async (names) => { added.push(names); });
  try {
    assert.equal(dialog.button("Add models").disabled, true);
    for (const name of [flash.name, small.name, unknown.name]) await click(dialog.checkbox(name));
    await setInputValue(dialog.input("input[type=search]"), "SMALL");
    assert.deepEqual(dialog.names(), [small.name]);
    assert.ok(dialog.button("Add 3 models"));
    await dialog.submit();
    assert.deepEqual(added, [[flash.name, small.name, unknown.name]]);
    assert.equal(dialog.closed(), 1);
  } finally {
    await dialog.cleanup();
  }
});

test("added models can't be picked again, and a failed save keeps the dialog open", async () => {
  const dialog = await renderDialog(async () => { throw new Error("The connection is gone."); }, undefined, new Set([flash.name]));
  try {
    assert.equal(dialog.checkbox(flash.name).disabled, true);
    assert.equal(dialog.checkbox(flash.name).checked, true);
    await click(dialog.checkbox(small.name));
    await dialog.submit();
    assert.equal(dialog.alert(), "The connection is gone.");
    assert.equal(dialog.closed(), 0);
  } finally {
    await dialog.cleanup();
  }
});

test("only a chat model that is known to lack tools says so, and it can still be picked", async () => {
  const [without, withTools] = [{ ...flash, name: "without", tools: false }, { ...flash, name: "with" }];
  const dialog = await renderDialog(async () => {}, [without, withTools, unknown, { ...embedding, tools: false }]);
  try {
    await click(dialog.button("All"));
    assert.match(dialog.row(without.name).textContent ?? "", /no tools/);
    assert.equal(dialog.checkbox(without.name).disabled, false);
    for (const { name } of [withTools, unknown, embedding]) assert.doesNotMatch(dialog.row(name).textContent ?? "", /tools/i);
  } finally {
    await dialog.cleanup();
  }
});

const cheap = { input: "0.0750000", output: "0.3000000" };

test("an estimated price is marked, and the mark is explained", async () => {
  const models = [
    { ...flash, price: { input: "2.0000000", output: "10.0000000" } },
    { ...small, estimated_price: cheap },
    { ...embedding, estimated_price: { input: "0.02", output: null } },
    unknown,
  ];
  const dialog = await renderDialog(async () => {}, models);
  try {
    await click(dialog.button("All"));
    const price = (name: string) => dialog.row(name).textContent?.match(/(input .* tokens(, estimated)?|Price in \$ per 1M unknown)/)?.[0];
    assert.deepEqual([flash, small, embedding, unknown].map(({ name }) => price(name)), [
      "input 2.00, output 10.00 dollars per million tokens",
      "input 0.08, output 0.30 dollars per million tokens, estimated",
      "input 0.02 dollars per million tokens, estimated",
      "Price in $ per 1M unknown",
    ]);
    assert.match(dialog.text(), /~\sestimated, the provider reports no price/);
  } finally {
    await dialog.cleanup();
  }
});

test("without estimates there is nothing to explain", async () => {
  const dialog = await renderDialog(async () => {}, [{ ...flash, price: { input: "0", output: "0" } }, unknown]);
  try {
    assert.match(dialog.row(flash.name).textContent ?? "", /input 0\.00, output 0\.00 dollars per million tokens~0\.00\/0\.00$/);
    assert.doesNotMatch(dialog.text(), /estimated/);
  } finally {
    await dialog.cleanup();
  }
});

test("a subscription has list prices", async () => {
  const dialog = await renderDialog(async () => {}, [{ ...flash, estimated_price: cheap }], undefined, true);
  try {
    assert.match(dialog.row(flash.name).textContent ?? "", /List price in \$ per 1MList price: input 0\.08/);
  } finally {
    await dialog.cleanup();
  }
});

test("a query matches its words in any order", () => {
  assert.equal(matchesQuery(flash, "flash gemini"), true);
  assert.equal(matchesQuery(flash, "gemini pro"), false);
  assert.equal(matchesQuery(flash, " "), true);
});

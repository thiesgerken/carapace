import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { click, installDom, renderReact, runInAct, setInputValue } from "../../test/react-test-utils";
import { matchesQuery, pickModel, type CatalogModel, type PickedModel } from "@/lib/model-catalog";

import { AddModelsDialog } from "./add-models-dialog";

const unknown: CatalogModel = { name: "self-hosted", kind: null, context_window: null, vision: null, tools: null, thinking: null, thinking_optional: null, thinking_efforts: null };
const flash: CatalogModel = { ...unknown, name: "gemini/gemini-3.5-flash", kind: "chat", context_window: 1_048_576, vision: true, tools: true, thinking: false };
const small: CatalogModel = { ...flash, name: "small-chat", context_window: 32_768 };
const embedding: CatalogModel = { ...unknown, name: "gemini/embedding", kind: "embedding", context_window: 2048 };

async function renderDialog(onAdd: (models: PickedModel[]) => Promise<void>, catalog = [flash, small, embedding, unknown], added = new Set<string>()) {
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
      <AddModelsDialog loadError={null} connectionName="LiteLLM proxy" catalog={catalog} addedNames={added} onAdd={onAdd} onClose={() => { closed += 1; }} />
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

test("picks survive a search, and the limit only lowers a context window", async () => {
  const added: PickedModel[][] = [];
  const dialog = await renderDialog(async (models) => { added.push(models); });
  try {
    assert.equal(dialog.button("Add models").disabled, true);
    for (const name of [flash.name, small.name, unknown.name]) await click(dialog.checkbox(name));
    await setInputValue(dialog.input("input[type=search]"), "SMALL");
    assert.deepEqual(dialog.names(), [small.name]);
    assert.ok(dialog.button("Add 3 models"));
    await dialog.submit();
    assert.deepEqual(added, [[
      { name: flash.name, max_input_tokens: 200_000 },
      { name: small.name, max_input_tokens: null },
      { name: unknown.name, max_input_tokens: null },
    ]]);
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
    await setInputValue(dialog.input("input[inputmode=numeric]"), "many");
    await dialog.submit();
    assert.equal(dialog.alert(), "Limit context to must be a positive whole number.");
    await setInputValue(dialog.input("input[inputmode=numeric]"), "");
    await dialog.submit();
    assert.equal(dialog.alert(), "The connection is gone.");
    assert.equal(dialog.closed(), 0);
  } finally {
    await dialog.cleanup();
  }
});

test("without a limit every model follows its provider", () => {
  assert.deepEqual(pickModel(flash, null), { name: flash.name, max_input_tokens: null });
});

test("a model of unknown size stores only a limit that changes something", () => {
  const unknown = { ...flash, context_window: null };
  assert.equal(pickModel(unknown, 200_000).max_input_tokens, null);
  assert.equal(pickModel(unknown, 100_000).max_input_tokens, 100_000);
});

test("a query matches its words in any order", () => {
  assert.equal(matchesQuery(flash, "flash gemini"), true);
  assert.equal(matchesQuery(flash, "gemini pro"), false);
  assert.equal(matchesQuery(flash, " "), true);
});

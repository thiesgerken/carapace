import assert from "node:assert/strict";
import test from "node:test";

import { formatPrice, type CatalogModel, thinkingChoices } from "./model-catalog";

const unknown: CatalogModel = {
  name: "m", kind: null, context_window: null, vision: null, tools: null, thinking: null, thinking_optional: null, thinking_efforts: null, price: null,
};
const all = ["default", "true", "false", "minimal", "low", "medium", "high", "xhigh"];

test("thinkingChoices offers what the provider supports, and everything if it doesn't say", () => {
  assert.deepEqual(thinkingChoices(null, "default"), all);
  assert.deepEqual(thinkingChoices(unknown, "default"), all);
  const levels = { ...unknown, thinking: true, thinking_efforts: ["low", "high", "max"] };
  assert.deepEqual(thinkingChoices({ ...levels, thinking_optional: true }, "default"), ["default", "false", "low", "high"]);
  assert.deepEqual(thinkingChoices({ ...levels, thinking_optional: false }, "default"), ["default", "low", "high"]);
  assert.deepEqual(thinkingChoices({ ...unknown, thinking: true, thinking_optional: false }, "default"), all.filter((choice) => choice !== "false"));
  assert.deepEqual(thinkingChoices({ ...unknown, thinking: false }, "default"), ["default"]);
});

test("thinkingChoices keeps a stored setting that the provider doesn't support", () => {
  assert.deepEqual(thinkingChoices({ ...unknown, thinking: false }, "medium"), ["default", "medium"]);
});

test("a price has two decimals in the page's language, and only a free model costs 0.00", () => {
  assert.deepEqual(["8", "0.1000000", "0.275", "0.004", "0"].map((amount) => formatPrice(amount, "en")), ["8.00", "0.10", "0.28", "<0.01", "0.00"]);
  assert.deepEqual(["40", "0.004"].map((amount) => formatPrice(amount, "de")), ["40,00", "<0,01"]);
  assert.equal(formatPrice("8", "en", "currency"), "$8.00");
});

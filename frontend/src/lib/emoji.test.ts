import assert from "node:assert/strict";
import test from "node:test";

import { splitLeadingEmoji } from "./emoji";

test("a leading emoji and the space after it split off the title", () => {
  assert.deepEqual(splitLeadingEmoji("🧾 Steuerunterlagen sortieren"), { emoji: "🧾", text: "Steuerunterlagen sortieren" });
  assert.deepEqual(splitLeadingEmoji("🧾Steuer"), { emoji: "🧾", text: "Steuer" });
});

test("a leading emoji of several code points splits off as one", () => {
  for (const emoji of ["👨‍👩‍👧", "🇩🇪", "1️⃣", "👍🏽", "❤️", "🏳️‍🌈"]) {
    assert.deepEqual(splitLeadingEmoji(`${emoji} Title`), { emoji, text: "Title" }, emoji);
  }
});

test("only the first of several leading emoji splits off", () => {
  assert.deepEqual(splitLeadingEmoji("🧾🧾 Twice"), { emoji: "🧾", text: "🧾 Twice" });
});

test("a title that is only an emoji keeps no text", () => {
  assert.deepEqual(splitLeadingEmoji("🧾"), { emoji: "🧾", text: "" });
});

test("a title without a leading emoji stays whole", () => {
  assert.deepEqual(splitLeadingEmoji("Steuerunterlagen sortieren"), { emoji: null, text: "Steuerunterlagen sortieren" });
  assert.deepEqual(splitLeadingEmoji("Taxes 🧾 sorted"), { emoji: null, text: "Taxes 🧾 sorted" });
  assert.deepEqual(splitLeadingEmoji(" 🧾 indented"), { emoji: null, text: " 🧾 indented" });
  assert.deepEqual(splitLeadingEmoji(""), { emoji: null, text: "" });
});

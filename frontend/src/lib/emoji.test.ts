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

test("a title that is only an emoji stays whole, so its row keeps a title", () => {
  assert.deepEqual(splitLeadingEmoji("🧾"), { emoji: null, text: "🧾" });
  assert.deepEqual(splitLeadingEmoji("🧾  "), { emoji: null, text: "🧾  " });
});

test("a leading text symbol is no emoji to split off, unless it asks for emoji presentation", () => {
  for (const title of ["© 2026 report", "™ notes", "↗ Trends", "☺ Smile"]) {
    assert.deepEqual(splitLeadingEmoji(title), { emoji: null, text: title }, title);
  }
  assert.deepEqual(splitLeadingEmoji("©️ 2026 report"), { emoji: "©️", text: "2026 report" });
});

test("a title without a leading emoji stays whole", () => {
  assert.deepEqual(splitLeadingEmoji("Steuerunterlagen sortieren"), { emoji: null, text: "Steuerunterlagen sortieren" });
  assert.deepEqual(splitLeadingEmoji("Taxes 🧾 sorted"), { emoji: null, text: "Taxes 🧾 sorted" });
  assert.deepEqual(splitLeadingEmoji(" 🧾 indented"), { emoji: null, text: " 🧾 indented" });
  assert.deepEqual(splitLeadingEmoji(""), { emoji: null, text: "" });
});

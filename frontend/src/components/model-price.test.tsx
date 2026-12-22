import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import german from "../../messages/de.json";
import english from "../../messages/en.json";
import { installDom, renderReact } from "../../test/react-test-utils";
import type { TokenPrice } from "@/lib/model-catalog";

import { ModelPrice } from "./model-price";

/** What is visible of a price, in columns and compact, and what is read out. */
async function shown(locale: "en" | "de", price: TokenPrice, estimated = false): Promise<{ columns: string[]; compact: string; spoken: string }> {
  const restore = installDom();
  const props = { reported: estimated ? null : price, estimated: estimated ? price : null, subscription: false };
  const view = await renderReact(
    <NextIntlClientProvider locale={locale} messages={locale === "en" ? english : german} timeZone="UTC">
      <ModelPrice {...props} />
      <ModelPrice {...props} compact />
    </NextIntlClientProvider>,
  );
  try {
    const [columns, compact] = Array.from(view.container.querySelectorAll("[aria-hidden=true]"));
    const cells = Array.from(columns.children).filter((cell) => !cell.classList.contains("invisible"));
    return { columns: cells.map((cell) => cell.textContent), compact: compact.textContent, spoken: view.container.querySelector(".sr-only")!.textContent };
  } finally {
    await view.unmount();
    restore();
  }
}

const cases: [string, "en" | "de", TokenPrice, string[], string][] = [
  ["English puts the sign before each amount", "en", { input: "1", output: "5" }, ["$1.00", "/", "$5.00"], "$1.00 / $5.00"],
  ["German puts the sign after each amount", "de", { input: "1", output: "5" }, ["1,00$", "/", "5,00$"], "1,00$ / 5,00$"],
  ["a price over 100 is shown in full", "de", { input: "30", output: "180" }, ["30,00$", "/", "180,00$"], "30,00$ / 180,00$"],
  ["an input price can stand alone", "en", { input: "0.02", output: null }, ["$0.02", "", ""], "$0.02"],
];
for (const [name, locale, price, columns, compact] of cases) test(name, async () => {
  const visible = await shown(locale, price);
  assert.deepEqual([visible.columns, visible.compact], [columns, compact]);
});

test("the mark of an estimate comes first", async () => {
  const { columns, compact } = await shown("en", { input: "1", output: "5" }, true);
  assert.deepEqual({ columns, compact }, { columns: ["~", "$1.00", "/", "$5.00"], compact: "~$1.00 / $5.00" });
});

test("the gap before a German sign is only narrower to the eye", async () => {
  assert.match((await shown("de", { input: "1", output: "5" })).spoken, /1,00\u00a0\$.*5,00\u00a0\$/);
});

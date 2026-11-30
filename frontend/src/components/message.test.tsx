import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";
import { renderToStaticMarkup } from "react-dom/server";

import english from "../../messages/en.json";
import german from "../../messages/de.json";
import { LocaleProvider } from "./locale-provider";
import { Message } from "./message";

test("an assistant message without content says the agent gave no answer", () => {
  for (const [locale, messages] of [["en", english], ["de", german]] as const) {
    const render = (content: string) =>
      renderToStaticMarkup(
        <LocaleProvider>
          <NextIntlClientProvider locale={locale} messages={messages} timeZone="UTC">
            <Message message={{ kind: "assistant", content }} />
          </NextIntlClientProvider>
        </LocaleProvider>,
      );
    assert.ok(render("").includes(messages.message.noAnswer));
    assert.ok(render(" \n").includes(messages.message.noAnswer));
    assert.ok(!render("Done.").includes(messages.message.noAnswer));
  }
});

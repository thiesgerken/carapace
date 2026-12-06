import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";
import { renderToStaticMarkup } from "react-dom/server";

import english from "../../messages/en.json";
import german from "../../messages/de.json";
import { LocaleProvider } from "./locale-provider";
import { Message } from "./message";
import type { ChatMessage } from "@/lib/types";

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

test("a triggered turn shows the trigger header instead of the prompt in a user bubble", () => {
  const prompt = "This is an invocation of automation `digest` (Daily digest).";
  const html = renderToStaticMarkup(
    <LocaleProvider>
      <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
        <Message
          message={{
            kind: "user",
            content: prompt,
            trigger: { automation_id: "digest", automation_name: "Daily digest", kind: "cron", triggered_at: "2026-12-06T07:00:00Z" },
          }}
        />
      </NextIntlClientProvider>
    </LocaleProvider>,
  );
  assert.ok(html.includes(english.message.trigger.label));
  assert.ok(html.includes('href="/automations?automation=digest"'));
  assert.ok(html.includes(">Daily digest<"));
  assert.ok(html.includes(english.chatView.automationRun.trigger.cron));
  assert.ok(html.includes('dateTime="2026-12-06T07:00:00Z"'));
  assert.ok(!html.includes("invocation of automation"));
});

test("a user message without trigger stays a bubble", () => {
  const html = renderToStaticMarkup(
    <LocaleProvider>
      <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
        <Message message={{ kind: "user", content: "Hello there" }} />
      </NextIntlClientProvider>
    </LocaleProvider>,
  );
  assert.ok(html.includes("Hello there"));
  assert.ok(!html.includes(english.message.trigger.label));
});

test("a move between foreground and background says who moved the session and why", () => {
  const render = (message: Extract<ChatMessage, { kind: "visibility" }>) =>
    renderToStaticMarkup(
      <LocaleProvider>
        <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
          <Message message={message} />
        </NextIntlClientProvider>
      </LocaleProvider>,
    );
  const moved = render({ kind: "visibility", visibility: "background", actor: "user", timestamp: "2026-12-06T07:00:00Z" });
  assert.ok(moved.includes(english.message.visibility.background.user));
  assert.ok(moved.includes('dateTime="2026-12-06T07:00:00Z"'));
  const forward = render({ kind: "visibility", visibility: "foreground", actor: "agent", reason: "Which garage should I book?" });
  assert.ok(forward.includes(english.message.visibility.foreground.agent));
  assert.ok(forward.includes("Which garage should I book?"));
  const approval = render({ kind: "visibility", visibility: "foreground", actor: "system", cause: "needs_approval" });
  assert.ok(approval.includes(english.message.visibility.foreground.system));
  assert.ok(approval.includes(english.visibilityCause.needs_approval));
});

test("a trigger with the automation's icon draws it monochrome before the name; an older one has none", () => {
  const render = (automation_icon?: string) => renderToStaticMarkup(
    <LocaleProvider>
      <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
        <Message
          message={{
            kind: "user",
            content: "",
            trigger: { automation_id: "digest", automation_name: "Daily digest", automation_icon, kind: "cron", triggered_at: "2026-12-06T07:00:00Z" },
          }}
        />
      </NextIntlClientProvider>
    </LocaleProvider>,
  );
  // VS16 would make Chrome pick the colour emoji font, so the icon is drawn without it.
  assert.match(render("☀️"), /Noto Emoji[^>]*>☀<\/span>Daily digest</);
  assert.ok(!render().includes("Noto Emoji"));
});

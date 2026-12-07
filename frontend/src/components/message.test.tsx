import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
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

test("a move with a long reason is one divider line from sm up, and wraps centred like the trigger header on a phone", () => {
  const reason = "The plumber's invoice (€214) needs your approval before the end of the month, or the late fee applies";
  const render = (message: ChatMessage) =>
    new JSDOM(
      renderToStaticMarkup(
        <LocaleProvider>
          <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
            <Message message={message} />
          </NextIntlClientProvider>
        </LocaleProvider>,
      ),
    ).window.document.body.firstElementChild!;
  const move = render({ kind: "visibility", visibility: "foreground", actor: "agent", reason, timestamp: "2026-12-06T07:00:00Z" });
  const trigger = render({
    kind: "user",
    content: "run",
    trigger: { automation_id: "mail", automation_name: "Mail", kind: "cron", triggered_at: "2026-12-06T07:00:00Z" },
  }).querySelector("time")!.closest("div")!;
  const [rule, line] = Array.from(move.children);
  // One divider for both, so they cannot drift apart.
  assert.equal(line.className, trigger.children[1].className);
  assert.equal(rule.className, trigger.children[0].className);
  assert.match(line.className, /flex-wrap/, "a phone wraps centred");
  assert.match(line.className, /sm:flex-nowrap/, "from sm up one line");
  assert.match(rule.className, /sm:min-w-6/, "from sm up the rules keep a minimum width");
  assert.ok(line.getAttribute("title")?.includes(reason), "the full reason in the tooltip");
  const why = Array.from(line.querySelectorAll("span")).find((span) => span.textContent === `· ${reason}`)!;
  assert.match(why.className, /truncate/);
  assert.doesNotMatch(why.className, /text-foreground/, "muted like the rest");
  // The time is a part of its own: on a phone it wraps below, and it never shrinks.
  const time = line.querySelector("time")!;
  assert.equal(time.parentElement, line);
  assert.match(time.className, /shrink-0/);
});

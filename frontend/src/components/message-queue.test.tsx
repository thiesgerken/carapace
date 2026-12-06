import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";
import { renderToStaticMarkup } from "react-dom/server";

import english from "../../messages/en.json";
import type { QueuedMessage } from "@/lib/types";
import { QueueList } from "./message-queue";

const run = (automation_icon?: string | null): QueuedMessage => ({
  id: "q1",
  content: "This is an invocation of automation `digest` (Daily digest).",
  attachments: [],
  trigger: { automation_id: "digest", automation_name: "Daily digest", automation_icon, kind: "manual", triggered_at: "2026-12-06T07:00:00Z" },
  send_now: false,
  created_at: "2026-12-06T07:00:00Z",
});

const render = (message: QueuedMessage) =>
  renderToStaticMarkup(
    <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
      <QueueList messages={[message]} onRecall={() => {}} />
    </NextIntlClientProvider>,
  );

test("a queued run's badge shows its automation's icon, or the generic automation icon without one", () => {
  assert.match(render(run("☀️")), /Noto Emoji[^>]*>☀<\/span><span[^>]*>Daily digest</);
  assert.match(render(run(null)), /lucide-workflow/);
});

import assert from "node:assert/strict";
import test from "node:test";

import { runShorthand, type ShorthandContext } from "./shorthands";
import type { SessionInfo } from "./types";

const SERVER = "https://carapace.example.test";
const SESSION = { session_id: "s1", title: "Old", title_model_name: null } as unknown as SessionInfo;

/** Serve every request with *body* and record it as `METHOD path JSON-body`. */
function serve(requests: string[], body: (path: string) => unknown = () => SESSION): void {
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    requests.push(`${init?.method ?? "GET"} ${path}${init?.body ? ` ${String(init.body)}` : ""}`);
    return Response.json(body(path));
  }) as typeof fetch;
}

function context(updates: SessionInfo[] = []): ShorthandContext {
  return {
    server: SERVER,
    sessionId: "s1",
    session: SESSION,
    budgetGauges: [],
    defaultModelLabel: () => "default",
    onSessionUpdate: (session) => updates.push(session),
  };
}

test("a slash line that is no shorthand goes to the agent, and nothing is called", async () => {
  const requests: string[] = [];
  serve(requests);
  assert.equal(await runShorthand("/tmp/notes.txt please read", context()), null);
  assert.deepEqual(requests, []);
});

test("switching the title model sets it and retitles the session with it", async () => {
  const requests: string[] = [];
  const updates: SessionInfo[] = [];
  serve(requests);

  const result = await runShorthand("/model title anthropic:claude-haiku-5-5", context(updates));

  assert.deepEqual(requests, [
    'PATCH /api/sessions/s1 {"title_model_name":"anthropic:claude-haiku-5-5"}',
    "POST /api/sessions/s1/title/generate",
  ]);
  assert.equal(updates.length, 2);
  assert.deepEqual(result, { command: "model-title", data: { message: "Switched to: anthropic:claude-haiku-5-5" } });
});

test("switching all models patches every role at once, without retitling", async () => {
  const requests: string[] = [];
  serve(requests);
  await runShorthand("/model reset", context());
  assert.deepEqual(requests, [
    'PATCH /api/sessions/s1 {"agent_model_name":null,"sentinel_model_name":null,"title_model_name":null,"compaction_model_name":null}',
  ]);
});

test("a budget limit becomes the budget patch", async () => {
  const requests: string[] = [];
  serve(requests);
  await runShorthand("/budget tools 40", context());
  assert.deepEqual(requests, ['PATCH /api/sessions/s1 {"budget":{"tool_calls":"40"}}']);
});

test("compacting sends the focus and asks the chat to reload the history", async () => {
  const requests: string[] = [];
  const report = { mode: "manual", before_tokens: 10, after_tokens: 5 };
  serve(requests, () => report);
  const result = await runShorthand("/compact the open invoices", context());
  assert.deepEqual(requests, ['POST /api/sessions/s1/compaction {"focus":"the open invoices"}']);
  assert.deepEqual(result, { command: "compact", data: report, historyChanged: true });
});

test("a refused call fails with the server's reason", async () => {
  globalThis.fetch = (async () => Response.json({ detail: "Cannot compact while a turn runs" }, { status: 409 })) as typeof fetch;
  await assert.rejects(runShorthand("/compact", context()), /Cannot compact while a turn runs/);
});

test("a title model switch in a session without messages still succeeds, without a title", async () => {
  const requests: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    requests.push(`${init?.method ?? "GET"} ${path}`);
    return path.endsWith("/title/generate")
      ? Response.json({ detail: "Could not generate a title" }, { status: 409 })
      : Response.json(SESSION);
  }) as typeof fetch;

  const result = await runShorthand("/model title reset", context());

  assert.deepEqual(requests, ["PATCH /api/sessions/s1", "POST /api/sessions/s1/title/generate"]);
  assert.deepEqual(result, { command: "model-title", data: { message: "Reset to default: default (no title generated yet)" } });
});

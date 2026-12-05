import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";
import { renderToStaticMarkup } from "react-dom/server";

import english from "../../messages/en.json";
import { AdminSandboxesTable, imageLabel, sortSandboxes } from "./admin-sandboxes-view";
import type { AdminSandbox } from "@/lib/types";

const base: AdminSandbox = {
  sandbox_id: "demo-1",
  name: "carapace-sandbox-pool-11",
  kind: "assigned",
  status: "running",
  session_id: "demo-1",
  session_title: "Pancake recipe",
  user: "demo",
  image: "ghcr.io/example/carapace-sandbox:1.2.3",
  stale: false,
  created_at: "2026-12-01T10:00:00Z",
  cpu_percent: 12.5,
  cpu_cores: 1,
  memory_bytes: 300 * 1024 ** 2,
  memory_limit_bytes: 2 * 1024 ** 3,
  disk_bytes: 40 * 1024 ** 2,
  disk_measured_at: null,
  disk_limit_bytes: 1024 ** 3,
  prefetch_done: null,
  prefetch_total: null,
};

function render(sandboxes: AdminSandbox[]): string {
  return renderToStaticMarkup(
    <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
      <AdminSandboxesTable sandboxes={sandboxes} failed={false} now={Date.parse("2026-12-01T12:00:00Z")} />
    </NextIntlClientProvider>,
  );
}

test("the image label is the tag or a short digest", () => {
  assert.equal(imageLabel("ghcr.io/example/carapace-sandbox:1.2.3"), "1.2.3");
  assert.equal(imageLabel("localhost:5000/sandbox"), "sandbox");
  assert.equal(imageLabel("sandbox@sha256:0123456789abcdef0123"), "0123456789ab");
  assert.equal(imageLabel("carapace-sandbox:8c78hhklzn791sgpavjwiyfxcc25npqj"), "8c78hhklzn79");
});

test("a session sandbox shows its session, resource name, user, usage and age; a stale pool member says so", () => {
  const html = render([
    base,
    { ...base, sandbox_id: "pool-aa", name: "carapace-sandbox-pool-aa", kind: "warm", session_id: null, session_title: null, user: null, stale: true, cpu_percent: null, memory_bytes: null },
  ]);
  assert.ok(html.includes("Pancake recipe"));
  assert.ok(html.includes('title="demo-1"'));
  assert.ok(html.includes(">carapace-sandbox-pool-11<"));
  assert.ok(html.includes('aria-label="Copy carapace-sandbox-pool-11"'));
  assert.ok(html.includes("12 %") || html.includes("13 %"));
  assert.ok(html.includes("300 MB"));
  assert.ok(html.includes("2 hours ago"));
  assert.ok(html.includes(">carapace-sandbox-pool-aa<"));
  assert.ok(html.includes(english.admin.sandboxes.stale));
  assert.ok(html.includes(english.admin.sandboxes.notSampled));
});

test("a hot sandbox shows the user it is pre-assigned to", () => {
  const html = render([{ ...base, sandbox_id: "pool-bb", name: "carapace-sandbox-pool-bb", kind: "hot", session_id: null, session_title: null, user: "demo", cpu_percent: null, memory_bytes: null }]);
  assert.ok(html.includes(english.admin.sandboxes.kinds.hot));
  assert.ok(html.includes(">demo<"));
  assert.ok(html.includes(">carapace-sandbox-pool-bb<"));
});

test("a hot sandbox shows how far its prefetch got", () => {
  const html = render([
    { ...base, sandbox_id: "pool-bb", kind: "hot", session_id: null, session_title: null, cpu_percent: null, memory_bytes: null, prefetch_done: 2, prefetch_total: 5 },
  ]);
  assert.ok(html.includes("2/5 skills"));
  assert.ok(html.includes(`title="${english.admin.sandboxes.prefetchHint.replace("'", "&#x27;")}"`));
});

test("a live disk value reads like memory; a measured one is muted and says how old it is", () => {
  const html = render([
    base,
    { ...base, sandbox_id: "demo-2", kind: "scaled_down", status: "scaled_down", cpu_percent: null, memory_bytes: null, disk_bytes: 312 * 1024 ** 2, disk_measured_at: "2026-12-01T09:00:00Z" },
  ]);
  assert.ok(html.includes('pr-4 tabular-nums"><span>40 MB<span class="text-muted-foreground"> / 1.0 GB</span></span>'));
  assert.ok(html.includes('<span class="text-muted-foreground" title="Last measured 3 hours ago">312 MB'));
  assert.equal(html.match(/Last measured/g)?.length, 1);
});

test("sorting puts sandboxes without a value last in both directions and keeps the server's order on ties", () => {
  const sandboxes: AdminSandbox[] = [
    { ...base, sandbox_id: "small", disk_bytes: 10 },
    { ...base, sandbox_id: "pool", kind: "warm", session_id: null, session_title: null, disk_bytes: null },
    { ...base, sandbox_id: "large", disk_bytes: 300 },
    { ...base, sandbox_id: "large-too", disk_bytes: 300 },
  ];
  const ids = (sorted: AdminSandbox[]) => sorted.map((sandbox) => sandbox.sandbox_id);

  assert.deepEqual(ids(sortSandboxes(sandboxes, { column: "disk", direction: "asc" }, "Untitled")), ["small", "large", "large-too", "pool"]);
  assert.deepEqual(ids(sortSandboxes(sandboxes, { column: "disk", direction: "desc" }, "Untitled")), ["large", "large-too", "small", "pool"]);
});

test("age ascending lists the youngest sandbox first", () => {
  const sandboxes: AdminSandbox[] = [
    { ...base, sandbox_id: "old", created_at: "2026-11-01T10:00:00Z" },
    { ...base, sandbox_id: "suspended", created_at: null },
    { ...base, sandbox_id: "new", created_at: "2026-12-01T10:00:00Z" },
  ];

  assert.deepEqual(sortSandboxes(sandboxes, { column: "age", direction: "asc" }, "Untitled").map((sandbox) => sandbox.sandbox_id), ["new", "old", "suspended"]);
});

test("kind sorts in the server's order, session by its shown label", () => {
  const sandboxes: AdminSandbox[] = [
    { ...base, sandbox_id: "warm", kind: "warm", session_id: null, session_title: null },
    { ...base, sandbox_id: "scaled", kind: "scaled_down", session_title: "Zebra facts" },
    { ...base, sandbox_id: "untitled", session_title: null },
    { ...base, sandbox_id: "hot", kind: "hot", session_id: null, session_title: null },
    { ...base, sandbox_id: "assigned", session_title: "Apple pie" },
  ];
  const ids = (sorted: AdminSandbox[]) => sorted.map((sandbox) => sandbox.sandbox_id);

  assert.deepEqual(ids(sortSandboxes(sandboxes, { column: "kind", direction: "asc" }, "Untitled")), ["untitled", "assigned", "hot", "warm", "scaled"]);
  assert.deepEqual(ids(sortSandboxes(sandboxes, { column: "session", direction: "asc" }, "Untitled")), ["assigned", "untitled", "scaled", "warm", "hot"]);
});

test("the headers are buttons, and only prefetch can't sort", () => {
  const html = render([base]);
  assert.equal(html.match(/<button type="button"[^>]*>(Kind|User|Session|State|Age|Image|CPU|Memory|Disk)</g)?.length, 9);
  assert.ok(html.includes(">Prefetch</th>"));
  assert.ok(!html.includes("aria-sort"));
});

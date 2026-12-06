import assert from "node:assert/strict";
import test from "node:test";

import type { SessionInfo } from "@/lib/types";
import { upsertSession } from "./app-shell-context";

function session(id: string, overrides: Partial<SessionInfo> = {}): SessionInfo {
  return {
    session_id: id,
    origin: "user",
    owner: null,
    visibility: "foreground",
    foreground_reason: null,
    foreground_cause: null,
    created_at: "2026-12-01T08:00:00Z",
    last_active: "2026-12-01T08:00:00Z",
    title: id,
    attributes: { private: false, archived: false, pinned: false, favorite: false, unattended: false, ask_mode: false, yolo_mode: false },
    budget: {},
    activated_rules: [],
    disabled_rules: [],
    message_count: 2,
    status: { needs_you: false, running: false, unread: false, failed: false },
    ...overrides,
  };
}

const noPending = new Map<string, SessionInfo["sandbox"]>();

test("a pushed session replaces its row, or comes first when the list didn't have it yet", () => {
  const older = session("older");
  const listed = session("listed");
  const replied = session("listed", { last_active: "2026-12-02T08:00:00Z", status: { needs_you: false, running: false, unread: true, failed: false } });

  const updated = upsertSession([older, listed], replied, noPending, false);
  assert.deepEqual(updated.map((entry) => [entry.session_id, entry.status.unread]), [["listed", true], ["older", false]]);

  const fresh = session("fresh", { last_active: "2026-12-03T08:00:00Z" });
  assert.deepEqual(upsertSession(updated, fresh, noPending, false).map((entry) => entry.session_id), ["fresh", "listed", "older"]);
});

test("a pushed archived session leaves a list without archived sessions and stays in one with them", () => {
  const archived = session("gone", { attributes: { ...session("gone").attributes, archived: true } });
  const current = [session("gone"), session("kept")];

  assert.deepEqual(upsertSession(current, archived, noPending, false).map((entry) => entry.session_id), ["kept"]);
  assert.deepEqual(upsertSession([session("kept")], archived, noPending, false).map((entry) => entry.session_id), ["kept"]);
  assert.equal(upsertSession(current, archived, noPending, true).find((entry) => entry.session_id === "gone")?.attributes.archived, true);
});

test("a pushed session keeps a sandbox update that is newer than the one it carries", () => {
  const stale = { exists: true, status: "stopped" as const, storage_present: true, updated_at: "2026-12-01T08:00:00Z" };
  const fresh = { exists: true, status: "running" as const, storage_present: true, updated_at: "2026-12-01T09:00:00Z" };

  const updated = upsertSession([session("a")], session("a", { sandbox: stale }), new Map([["a", fresh]]), false);
  assert.equal(updated[0].sandbox, fresh);
});

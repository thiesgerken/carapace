import assert from "node:assert/strict";
import test from "node:test";

import { layoutSidebar, REVEAL_STEP, type GroupableSession, type Reveal, type SidebarLayout } from "./session-groups";
import type { SessionOwner } from "./types";

// Local times: the date groups follow the user's calendar days.
const NOW = new Date(2026, 11, 6, 12);
const daysAgo = (days: number, hour = 10): string => new Date(2026, 11, 6 - days, hour).toISOString();

const digest: SessionOwner = { kind: "automation", id: "digest", name: "Daily digest" };
const mail: SessionOwner = { kind: "automation", id: "mail", name: "Mail triage" };
const diary: SessionOwner = { kind: "automation", id: "diary", name: "Diary reminder" };

type Overrides = Partial<Omit<GroupableSession, "attributes" | "status">> & {
  attributes?: Partial<GroupableSession["attributes"]>;
  status?: Partial<GroupableSession["status"]>;
};

function session(session_id: string, last_active: string, overrides: Overrides = {}): GroupableSession {
  return {
    session_id,
    last_active,
    owner: null,
    visibility: "foreground",
    ...overrides,
    attributes: { private: false, archived: false, pinned: false, favorite: false, unattended: false, ask_mode: false, yolo_mode: false, ...overrides.attributes },
    status: { needs_you: false, running: false, unread: false, failed: false, ...overrides.status },
  };
}

const hidden: Reveal = new Map();

const showAll = (sessions: GroupableSession[]): Reveal =>
  new Map(layoutSidebar(sessions, hidden, NOW).backgroundGroups.map((key) => [key, REVEAL_STEP]));

/** Each group as its key and row ids; revealed background rows carry a `~`. */
function outline(layout: SidebarLayout<GroupableSession>): Record<string, string[]> {
  return Object.fromEntries(layout.groups.map((group) => [group.key, group.rows.map((row) => (row.background ? `~${row.session.session_id}` : row.session.session_id))]));
}

test("automation groups come first, by latest foreground activity, then the date groups of chats", () => {
  const layout = layoutSidebar(
    [
      session("chat-today", daysAgo(0, 11)),
      session("mail-new-bg", daysAgo(0, 11), { owner: mail, visibility: "background" }),
      session("digest-today", daysAgo(0, 7), { owner: digest }),
      session("chat-yesterday", daysAgo(1)),
      session("mail-old", daysAgo(2), { owner: mail }),
      session("digest-old", daysAgo(3), { owner: digest }),
      session("chat-week", daysAgo(7)),
      session("chat-month", daysAgo(30)),
      session("chat-november", "2026-11-02T10:00:00"),
      session("chat-last-year", "2025-12-24T10:00:00"),
      session("chat-broken", "not a date"),
    ],
    hidden,
    NOW,
  );

  assert.deepEqual(outline(layout), {
    "automation:digest": ["digest-today", "digest-old"],
    "automation:mail": ["mail-old"],
    today: ["chat-today"],
    yesterday: ["chat-yesterday"],
    last7Days: ["chat-week"],
    last30Days: ["chat-month"],
    "2026-10": ["chat-november"],
    "2025-11": ["chat-last-year"],
    unknownDate: ["chat-broken"],
  });
  assert.deepEqual(layout.groups[0].heading, { kind: "automation", owner: digest });
  assert.deepEqual(layout.groups.at(-2)?.heading, { kind: "month", year: 2025, month: 11 });
});

test("background sessions hide in their group's hint, with running and failed but no unread", () => {
  const layout = layoutSidebar(
    [
      session("mail-fg", daysAgo(0), { owner: mail }),
      session("mail-1", daysAgo(0), { owner: mail, visibility: "background", status: { running: true, unread: true } }),
      session("mail-2", daysAgo(1), { owner: mail, visibility: "background" }),
      session("digest-fg", daysAgo(0), { owner: digest }),
      session("digest-1", daysAgo(1), { owner: digest, visibility: "background", status: { unread: true } }),
      session("chat", daysAgo(0)),
      session("chat-bg", daysAgo(0), { visibility: "background", status: { failed: true } }),
    ],
    hidden,
    NOW,
  );

  assert.deepEqual(outline(layout), { "automation:mail": ["mail-fg"], "automation:digest": ["digest-fg"], today: ["chat"] });
  assert.deepEqual(
    layout.groups.map((group) => [group.background, group.revealed, group.more]),
    [
      [{ count: 2, running: true, failed: false }, false, 0],
      [{ count: 1, running: false, failed: false }, false, 0],
      [{ count: 1, running: false, failed: true }, false, 0],
    ],
  );
  assert.deepEqual(layout.background, { count: 4, running: true, failed: true });
});

test("a group without a foreground session takes no room and counts only in the global hint", () => {
  const layout = layoutSidebar(
    [
      session("chat", daysAgo(0)),
      session("diary-1", daysAgo(0), { owner: diary, visibility: "background", status: { failed: true } }),
      session("old-chat-bg", daysAgo(3), { visibility: "background" }),
    ],
    hidden,
    NOW,
  );

  assert.deepEqual(outline(layout), { today: ["chat"] });
  assert.equal(layout.groups[0].background, null);
  assert.deepEqual(layout.background, { count: 2, running: false, failed: true });
});

test("a revealed group shows its background sessions in place, up to its limit", () => {
  const sessions = [
    session("bg-1", daysAgo(0, 11), { owner: mail, visibility: "background" }),
    session("fg", daysAgo(0, 9), { owner: mail }),
    ...[2, 3, 4, 5, 6, 7].map((n) => session(`bg-${n}`, daysAgo(n), { owner: mail, visibility: "background" })),
    session("digest-fg", daysAgo(1), { owner: digest }),
    session("digest-bg", daysAgo(1), { owner: digest, visibility: "background" }),
  ];

  const first = layoutSidebar(sessions, new Map([["automation:mail", REVEAL_STEP]]), NOW);
  assert.deepEqual(outline(first), {
    "automation:mail": ["~bg-1", "fg", "~bg-2", "~bg-3", "~bg-4", "~bg-5"],
    "automation:digest": ["digest-fg"],
  });
  assert.deepEqual([first.groups[0].revealed, first.groups[0].more], [true, 2]);
  assert.deepEqual([first.groups[1].revealed, first.groups[1].more], [false, 0]);

  const more = layoutSidebar(sessions, new Map([["automation:mail", 2 * REVEAL_STEP]]), NOW);
  assert.deepEqual(outline(more)["automation:mail"], ["~bg-1", "fg", "~bg-2", "~bg-3", "~bg-4", "~bg-5", "~bg-6", "~bg-7"]);
  assert.equal(more.groups[0].more, 0);
});

test("revealing all also lists groups without a foreground session, after the others", () => {
  const sessions = [
    session("diary-1", daysAgo(0, 11), { owner: diary, visibility: "background" }),
    session("digest-fg", daysAgo(1), { owner: digest }),
    ...[1, 2, 3, 4, 5, 6].map((n) => session(`digest-bg-${n}`, daysAgo(n + 1), { owner: digest, visibility: "background" })),
    session("chat", daysAgo(0)),
    session("old-chat-bg", daysAgo(3), { visibility: "background" }),
  ];
  const layout = layoutSidebar(sessions, showAll(sessions), NOW);

  assert.deepEqual(outline(layout), {
    "automation:digest": ["digest-fg", "~digest-bg-1", "~digest-bg-2", "~digest-bg-3", "~digest-bg-4", "~digest-bg-5"],
    "automation:diary": ["~diary-1"],
    today: ["chat"],
    last7Days: ["~old-chat-bg"],
  });
  assert.deepEqual(layout.groups.map((group) => group.more), [1, 0, 0, 0]);
  assert.deepEqual(layout.background, { count: 8, running: false, failed: false });
  assert.deepEqual(layout.backgroundGroups, ["automation:diary", "automation:digest", "last7Days"]);
});

test("pinned foreground sessions go on top whatever their owner; a pinned background session stays in its group", () => {
  const layout = layoutSidebar(
    [
      session("digest-pinned", daysAgo(0), { owner: digest, attributes: { pinned: true } }),
      session("chat-pinned", daysAgo(9), { attributes: { pinned: true } }),
      session("digest-fg", daysAgo(1), { owner: digest }),
      session("digest-pinned-bg", daysAgo(2), { owner: digest, visibility: "background", attributes: { pinned: true } }),
    ],
    hidden,
    NOW,
  );

  assert.deepEqual(layout.pinned.map((pinned) => pinned.session_id), ["digest-pinned", "chat-pinned"]);
  assert.deepEqual(outline(layout), { "automation:digest": ["digest-fg"] });
  assert.equal(layout.groups[0].background?.count, 1);
});

test("an automation whose only foreground session is pinned keeps its group and hint", () => {
  const layout = layoutSidebar(
    [
      session("digest-pinned", daysAgo(0), { owner: digest, attributes: { pinned: true } }),
      session("digest-bg", daysAgo(1), { owner: digest, visibility: "background" }),
    ],
    hidden,
    NOW,
  );

  assert.deepEqual(layout.pinned.map((pinned) => pinned.session_id), ["digest-pinned"]);
  assert.deepEqual(outline(layout), { "automation:digest": [] });
  assert.deepEqual(layout.groups[0].background, { count: 1, running: false, failed: false });
});

test("archived sessions appear in no group and no count", () => {
  const archived = { attributes: { archived: true } };
  const layout = layoutSidebar(
    [
      session("chat", daysAgo(0)),
      session("chat-archived", daysAgo(0), archived),
      session("digest-archived", daysAgo(0), { owner: digest, ...archived }),
      session("bg-archived", daysAgo(0), { visibility: "background", status: { running: true }, ...archived }),
      session("pinned-archived", daysAgo(0), { attributes: { archived: true, pinned: true } }),
    ],
    new Map([["today", REVEAL_STEP]]),
    NOW,
  );

  assert.deepEqual(outline(layout), { today: ["chat"] });
  assert.deepEqual(layout.pinned, []);
  assert.equal(layout.background, null);
});

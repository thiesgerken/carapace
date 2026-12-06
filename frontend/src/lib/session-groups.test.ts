import assert from "node:assert/strict";
import test from "node:test";

import {
  CHATS_KEY,
  layoutSidebar,
  type GroupableSession,
  type Reveal,
  type SidebarLayout,
} from "./session-groups";
import type { BackgroundGroupSummary, SessionOwner } from "./types";

// Local times: the date groups follow the user's calendar days.
const NOW = new Date(2026, 11, 6, 12);
const daysAgo = (days: number, hour = 10): string => new Date(2026, 11, 6 - days, hour).toISOString();

const digest: SessionOwner = { kind: "automation", id: "digest", name: "Daily digest", icon: null };
const mail: SessionOwner = { kind: "automation", id: "mail", name: "Mail triage", icon: null };
const diary: SessionOwner = { kind: "automation", id: "diary", name: "Diary reminder", icon: null };

type Overrides = Partial<Omit<GroupableSession, "attributes">> & { attributes?: Partial<GroupableSession["attributes"]> };

function session(session_id: string, last_active: string, overrides: Overrides = {}): GroupableSession {
  return {
    session_id,
    last_active,
    owner: null,
    ...overrides,
    attributes: { private: false, archived: false, pinned: false, favorite: false, unattended: false, ask_mode: false, yolo_mode: false, ...overrides.attributes },
  };
}

function summary(owner: SessionOwner | null, count: number, flags: { running?: boolean; failed?: boolean } = {}): BackgroundGroupSummary {
  return { owner, count, running: false, failed: false, ...flags };
}

const hidden: Reveal<GroupableSession> = new Map();

/** Each group as its key and row ids; revealed background rows carry a `~`. */
function outline(layout: SidebarLayout<GroupableSession>): Record<string, string[]> {
  return Object.fromEntries(layout.groups.map((group) => [group.key, group.rows.map((row) => (row.background ? `~${row.session.session_id}` : row.session.session_id))]));
}

test("automation groups come first, by latest foreground activity, then the date groups of chats", () => {
  const layout = layoutSidebar(
    [
      session("chat-today", daysAgo(0, 11)),
      session("digest-today", daysAgo(0, 7), { owner: digest }),
      session("chat-yesterday", daysAgo(1)),
      session("mail-old", daysAgo(2), { owner: mail }),
      session("digest-old", daysAgo(3), { owner: digest }),
      session("mail-older", daysAgo(5), { owner: mail }),
      session("chat-week", daysAgo(7)),
      session("chat-month", daysAgo(30)),
      session("chat-november", "2026-11-02T10:00:00"),
      session("chat-last-year", "2025-12-24T10:00:00"),
      session("chat-broken", "not a date"),
    ],
    [],
    hidden,
    NOW,
  );

  assert.deepEqual(outline(layout), {
    "automation:digest": ["digest-today", "digest-old"],
    "automation:mail": ["mail-old", "mail-older"],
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
  assert.equal(layout.background, null);
});

test("hints come from the server's summaries; an automation without a foreground session counts only globally", () => {
  const layout = layoutSidebar(
    [session("mail-fg", daysAgo(0), { owner: mail }), session("digest-fg", daysAgo(1), { owner: digest }), session("chat", daysAgo(0))],
    [summary(mail, 9, { running: true }), summary(diary, 3, { failed: true }), summary(null, 2), summary(digest, 0)],
    hidden,
    NOW,
  );

  // Digest's only session is in the foreground, so it sits among the chats.
  assert.deepEqual(outline(layout), { "automation:mail": ["mail-fg"], today: ["chat"], yesterday: ["digest-fg"] });
  assert.deepEqual(layout.groups[0].hint, { key: "automation:mail", background: { count: 9, running: true, failed: false }, revealed: false, more: 0 });
  assert.equal(layout.groups[1].hint, null);
  assert.equal(layout.groups[2].hint, null);
  assert.deepEqual(layout.chats, { key: CHATS_KEY, background: { count: 2, running: false, failed: false }, revealed: false, more: 0 });
  assert.deepEqual(layout.background, { count: 14, running: true, failed: true });
  assert.deepEqual(layout.backgroundGroups, ["automation:mail", "automation:diary", CHATS_KEY]);
});

test("a revealed group merges its loaded background pages into its rows by activity", () => {
  const foreground = [session("fg", daysAgo(0, 9), { owner: mail }), session("digest-fg", daysAgo(1), { owner: digest })];
  const summaries = [summary(mail, 7), summary(digest, 1)];
  const page = [session("bg-1", daysAgo(0, 11), { owner: mail }), ...[2, 3, 4, 5].map((n) => session(`bg-${n}`, daysAgo(n), { owner: mail }))];

  const layout = layoutSidebar(foreground, summaries, new Map([["automation:mail", page]]), NOW);
  assert.deepEqual(outline(layout), { "automation:mail": ["~bg-1", "fg", "~bg-2", "~bg-3", "~bg-4", "~bg-5"], "automation:digest": ["digest-fg"] });
  assert.deepEqual([layout.groups[0].hint?.revealed, layout.groups[0].hint?.more], [true, 2]);
  assert.deepEqual([layout.groups[1].hint?.revealed, layout.groups[1].hint?.more], [false, 0]);

  const loading = layoutSidebar(foreground, summaries, new Map([["automation:mail", []]]), NOW);
  assert.deepEqual([loading.groups[0].hint?.revealed, loading.groups[0].hint?.more], [true, 7]);
});

test("a session in both the foreground list and a loaded page shows once, as foreground", () => {
  const layout = layoutSidebar(
    [session("moved", daysAgo(0, 9), { owner: mail })],
    [summary(mail, 2)],
    new Map([["automation:mail", [session("moved", daysAgo(0, 9), { owner: mail }), session("bg", daysAgo(1), { owner: mail })]]]),
    NOW,
  );

  assert.deepEqual(outline(layout), { "automation:mail": ["moved", "~bg"] });
});

test("revealed chats without owner land in their date groups", () => {
  const layout = layoutSidebar(
    [session("chat", daysAgo(0, 9))],
    [summary(null, 2)],
    new Map([[CHATS_KEY, [session("chat-bg-new", daysAgo(0, 11)), session("chat-bg-old", daysAgo(3))]]]),
    NOW,
  );

  assert.deepEqual(outline(layout), { today: ["~chat-bg-new", "chat"], last7Days: ["~chat-bg-old"] });
  assert.deepEqual([layout.chats?.revealed, layout.chats?.more], [true, 0]);
});

test("revealing a group without a foreground session lists it after the others, in summary order", () => {
  const layout = layoutSidebar(
    [session("digest-fg", daysAgo(1), { owner: digest })],
    [summary(mail, 1), summary(diary, 1), summary(digest, 1)],
    new Map([
      ["automation:diary", [session("diary-1", daysAgo(0), { owner: diary })]],
      ["automation:mail", [session("mail-1", daysAgo(0), { owner: mail })]],
      ["automation:digest", []],
    ]),
    NOW,
  );

  assert.deepEqual(outline(layout), { "automation:digest": ["digest-fg"], "automation:mail": ["~mail-1"], "automation:diary": ["~diary-1"] });
  assert.deepEqual(layout.groups[1].heading, { kind: "automation", owner: mail });
});

test("pinned foreground sessions go on top, and still keep their automation's group and hint", () => {
  const layout = layoutSidebar(
    [
      session("digest-pinned", daysAgo(0), { owner: digest, attributes: { pinned: true } }),
      session("chat-pinned", daysAgo(9), { attributes: { pinned: true } }),
      session("mail-pinned", daysAgo(0), { owner: mail, attributes: { pinned: true } }),
    ],
    [summary(digest, 1)],
    hidden,
    NOW,
  );

  assert.deepEqual(layout.pinned.map((pinned) => pinned.session_id), ["digest-pinned", "chat-pinned", "mail-pinned"]);
  assert.deepEqual(outline(layout), { "automation:digest": [] });
  assert.equal(layout.groups[0].hint?.background.count, 1);
});

test("archived sessions in the loaded list appear in no group", () => {
  const archived = { attributes: { archived: true } };
  const layout = layoutSidebar(
    [
      session("chat", daysAgo(0)),
      session("chat-archived", daysAgo(0), archived),
      session("digest-archived", daysAgo(0), { owner: digest, ...archived }),
      session("pinned-archived", daysAgo(0), { attributes: { archived: true, pinned: true } }),
    ],
    [],
    hidden,
    NOW,
  );

  assert.deepEqual(outline(layout), { today: ["chat"] });
  assert.deepEqual(layout.pinned, []);
});

test("hidden background sessions count those behind closed hints and the pages a revealed one has not loaded", () => {
  const foreground = [session("digest-1", daysAgo(0), { owner: digest }), session("mail-1", daysAgo(0), { owner: mail })];
  const summaries = [summary(digest, 3), summary(mail, 1), summary(null, 2)];
  const digestPage = [session("digest-bg-1", daysAgo(1), { owner: digest })];
  const mailPage = [session("mail-bg", daysAgo(1), { owner: mail })];
  const chatsPage = [session("chat-bg-1", daysAgo(1)), session("chat-bg-2", daysAgo(2))];
  const hiddenWith = (reveal: Reveal<GroupableSession>) => layoutSidebar(foreground, summaries, reveal, NOW).hiddenBackground;

  assert.equal(hiddenWith(hidden), 6);
  assert.equal(hiddenWith(new Map([["automation:mail", mailPage]])), 5);
  assert.equal(hiddenWith(new Map([["automation:digest", digestPage], ["automation:mail", mailPage], [CHATS_KEY, chatsPage]])), 2);
  // A reveal whose first page is still loading shows nothing yet.
  assert.equal(hiddenWith(new Map([["automation:mail", []]])), 6);
  assert.equal(hiddenWith(new Map([["automation:digest", [...digestPage, ...digestPage, ...digestPage]], ["automation:mail", mailPage], [CHATS_KEY, chatsPage]])), 0);
});

test("an automation whose only session is an unpinned foreground one gets no group; its row sits among the chats", () => {
  const layoutOf = (foreground: GroupableSession[], summaries: BackgroundGroupSummary[] = [], reveal: Reveal<GroupableSession> = hidden) =>
    outline(layoutSidebar([session("chat", daysAgo(1)), ...foreground], summaries, reveal, NOW));
  const digestToday = session("digest-today", daysAgo(0), { owner: digest });

  assert.deepEqual(layoutOf([digestToday]), { today: ["digest-today"], yesterday: ["chat"] });
  // A background session, hidden or revealed, is a second session: the group and its hint stay.
  assert.deepEqual(layoutOf([digestToday], [summary(digest, 1)]), { "automation:digest": ["digest-today"], yesterday: ["chat"] });
  const digestBackground = session("digest-bg", daysAgo(2), { owner: digest });
  assert.deepEqual(
    layoutOf([digestToday], [summary(digest, 1)], new Map([["automation:digest", [digestBackground]]])),
    { "automation:digest": ["digest-today", "~digest-bg"], yesterday: ["chat"] },
  );
  // Only a background session: no group until it is revealed, as for any automation without a foreground session.
  assert.deepEqual(layoutOf([], [summary(digest, 1)]), { yesterday: ["chat"] });
  assert.deepEqual(layoutOf([], [summary(digest, 1)], new Map([["automation:digest", [digestBackground]]])), {
    "automation:digest": ["~digest-bg"],
    yesterday: ["chat"],
  });
  assert.deepEqual(layoutOf([digestToday, session("digest-old", daysAgo(3), { owner: digest })]), {
    "automation:digest": ["digest-today", "digest-old"],
    yesterday: ["chat"],
  });
  // A pinned one sits on top and gets no group, as before.
  const pinned = layoutSidebar([session("digest-pinned", daysAgo(0), { owner: digest, attributes: { pinned: true } })], [], hidden, NOW);
  assert.deepEqual(pinned.pinned.map((entry) => entry.session_id), ["digest-pinned"]);
  assert.deepEqual(outline(pinned), {});
});

import type { BackgroundGroupSummary, BackgroundSummary, SessionInfo, SessionOwner } from "./types";

/** What the sidebar layout reads of a session list item. */
export type GroupableSession = Pick<SessionInfo, "session_id" | "last_active" | "attributes" | "owner">;

/** The date groups of chats without owner; the values are the `sidebar.sections` message keys. */
export type Period = "today" | "yesterday" | "last7Days" | "last30Days" | "unknownDate";

export type GroupHeading =
  | { kind: "automation"; owner: SessionOwner }
  | { kind: "period"; period: Period }
  /** `month` counts from 0, like `Date.getMonth()`. */
  | { kind: "month"; year: number; month: number };

export interface SessionRow<T> {
  session: T;
  /** A revealed background session, shown greyed out. */
  background: boolean;
}

/** The quiet line that stands for an owner's background sessions and reveals them. */
export interface BackgroundHint {
  /** The key of the owner's background in `Reveal` and `backgroundGroups`. */
  key: string;
  background: BackgroundSummary;
  revealed: boolean;
  /** Background sessions of a revealed hint that are not loaded yet. */
  more: number;
}

export interface SessionGroup<T> {
  key: string;
  heading: GroupHeading;
  /** Foreground sessions and the revealed background ones, most recently active first. */
  rows: SessionRow<T>[];
  hint: BackgroundHint | null;
}

export interface SidebarLayout<T> {
  /** Pinned foreground sessions, above all groups, whatever their owner. */
  pinned: T[];
  /** Automation groups, then date groups. */
  groups: SessionGroup<T>[];
  /** The one hint for background chats without owner; their revealed rows sit in the date groups. */
  chats: BackgroundHint | null;
  /** Every background session, also those of automations that are not listed. */
  background: BackgroundSummary | null;
  /** Background sessions without a row: those behind a hint that is not revealed, and pages a revealed one has not loaded. */
  hiddenBackground: number;
  /** Keys of every owner with background sessions, listed or not: what "Show all" reveals. */
  backgroundGroups: string[];
}

/** The loaded background sessions of every revealed hint, by its key; an empty list is revealed but still loading. */
export type Reveal<T> = ReadonlyMap<string, readonly T[]>;

/** The page size of a hint's background sessions, so "Show all" does not dump dozens of rows. */
export const REVEAL_STEP = 5;

/** The key of the chats without owner. */
export const CHATS_KEY = "chats";

export function backgroundKey(owner: SessionOwner | null): string {
  return owner ? `automation:${owner.id}` : CHATS_KEY;
}

type DateHeading = Exclude<GroupHeading, { kind: "automation" }>;

/**
 * What the sidebar shows: automation groups ordered by their latest foreground activity, then the date groups of
 * chats without owner. `foreground` is the loaded session list, `summaries` the server's background summaries and
 * `reveal` the loaded background pages. An automation group is listed when it has a foreground session (pinned ones
 * included, though they sit on top) and something to show, or when it is revealed; an automation whose only session
 * is an unpinned foreground one has no group, its row sits in the date groups.
 */
export function layoutSidebar<T extends GroupableSession>(
  foreground: readonly T[],
  summaries: readonly BackgroundGroupSummary[],
  reveal: Reveal<T>,
  now: Date,
): SidebarLayout<T> {
  const live = foreground.filter((session) => !session.attributes.archived);
  const counted = summaries.filter((summary) => summary.count > 0);
  const hints = new Map(counted.map((summary) => [backgroundKey(summary.owner), hintOf(summary, reveal)]));
  const byOwner = Map.groupBy(live, (session) => backgroundKey(session.owner));
  // The two lists can disagree for a moment after a move; the foreground list is the fresher source for a shown session.
  const inForeground = new Set(foreground.map((session) => session.session_id));
  const revealedRows = (key: string): SessionRow<T>[] =>
    (reveal.get(key) ?? []).filter((session) => !inForeground.has(session.session_id)).map((session) => ({ session, background: true }));
  const foregroundRows = (sessions: T[]): SessionRow<T>[] =>
    sessions.filter((session) => !session.attributes.pinned).map((session) => ({ session, background: false }));

  const owners = new Map<string, SessionOwner>();
  for (const owner of [...live.map((session) => session.owner), ...counted.map((summary) => summary.owner)]) {
    if (owner && !owners.has(backgroundKey(owner))) owners.set(backgroundKey(owner), owner);
  }
  // An automation with one session, in the foreground and not pinned, would be a heading over a single row: that
  // row sits among the chats instead, with its badge. Background sessions come from the summaries, which do not
  // change while pages load.
  const single = (key: string): boolean => {
    const members = byOwner.get(key) ?? [];
    return members.length === 1 && !members[0].attributes.pinned && !hints.has(key) && !reveal.has(key);
  };
  const automations = [...owners].filter(([key]) => !single(key)).flatMap(([key, owner]) => {
    const members = byOwner.get(key) ?? [];
    const rows = byActivity([...foregroundRows(members), ...revealedRows(key)]);
    const hint = hints.get(key) ?? null;
    const listed = (members.length > 0 && (rows.length > 0 || hint !== null)) || reveal.has(key);
    return listed ? [{ group: { key, heading: { kind: "automation" as const, owner }, rows, hint }, latest: latestActivity(members) }] : [];
  });

  const inlined = [...owners.keys()].filter(single).flatMap((key) => byOwner.get(key) ?? []);
  const dates = dateGroups(byActivity([...foregroundRows([...(byOwner.get(CHATS_KEY) ?? []), ...inlined]), ...revealedRows(CHATS_KEY)]), now);

  return {
    pinned: live.filter((session) => session.attributes.pinned),
    groups: [...automations.toSorted((a, b) => b.latest - a.latest).map(({ group }) => group), ...dates],
    chats: hints.get(CHATS_KEY) ?? null,
    background: total(counted),
    hiddenBackground: [...hints.values()].reduce((sum, hint) => sum + (hint.revealed ? hint.more : hint.background.count), 0),
    backgroundGroups: [...hints.keys()],
  };
}

/** *rows* in the date groups of their last activity, newest group first; rows keep their order within a group. */
export function dateGroups<T extends GroupableSession>(rows: SessionRow<T>[], now: Date): SessionGroup<T>[] {
  return [...Map.groupBy(rows, (row) => groupKey(dateHeading(row.session.last_active, now)))]
    .map(([key, grouped]) => ({ key, heading: dateHeading(grouped[0].session.last_active, now), rows: grouped, hint: null }))
    .toSorted((a, b) => dateRank(b.heading) - dateRank(a.heading));
}

function hintOf<T>(summary: BackgroundGroupSummary, reveal: Reveal<T>): BackgroundHint {
  const key = backgroundKey(summary.owner);
  const loaded = reveal.get(key);
  return {
    key,
    background: { count: summary.count, running: summary.running, failed: summary.failed },
    revealed: loaded !== undefined,
    more: loaded ? Math.max(0, summary.count - loaded.length) : 0,
  };
}

function total(summaries: BackgroundGroupSummary[]): BackgroundSummary | null {
  if (summaries.length === 0) return null;
  return {
    count: summaries.reduce((sum, summary) => sum + summary.count, 0),
    running: summaries.some((summary) => summary.running),
    failed: summaries.some((summary) => summary.failed),
  };
}

/** Unreadable dates sort last. */
function activity(session: GroupableSession): number {
  const parsed = Date.parse(session.last_active);
  return Number.isNaN(parsed) ? Number.MIN_SAFE_INTEGER : parsed;
}

function byActivity<T extends GroupableSession>(rows: SessionRow<T>[]): SessionRow<T>[] {
  return rows.toSorted((a, b) => activity(b.session) - activity(a.session));
}

/** Groups that are only listed because they are revealed have no foreground session and go last, in summary order. */
function latestActivity(sessions: GroupableSession[]): number {
  return Math.max(Number.MIN_SAFE_INTEGER, ...sessions.map(activity));
}

function groupKey(heading: DateHeading): string {
  return heading.kind === "period" ? heading.period : `${heading.year}-${heading.month}`;
}

/** Calendar days in the local time zone, which is what "today" and "yesterday" mean to the user. */
function dayNumber(date: Date): number {
  return Math.floor(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / 86_400_000);
}

function dateHeading(lastActive: string, now: Date): DateHeading {
  const parsed = Date.parse(lastActive);
  if (Number.isNaN(parsed)) return { kind: "period", period: "unknownDate" };
  const date = new Date(parsed);
  const days = dayNumber(now) - dayNumber(date);
  if (days <= 0) return { kind: "period", period: "today" };
  if (days === 1) return { kind: "period", period: "yesterday" };
  if (days <= 7) return { kind: "period", period: "last7Days" };
  if (days <= 30) return { kind: "period", period: "last30Days" };
  return { kind: "month", year: date.getFullYear(), month: date.getMonth() };
}

const PERIOD_RANK: Record<Period, number> = {
  today: Number.MAX_SAFE_INTEGER,
  yesterday: Number.MAX_SAFE_INTEGER - 1,
  last7Days: Number.MAX_SAFE_INTEGER - 2,
  last30Days: Number.MAX_SAFE_INTEGER - 3,
  unknownDate: Number.MIN_SAFE_INTEGER,
};

/** Newest first: the fixed periods, then months, then sessions without a readable date. */
function dateRank(heading: DateHeading): number {
  switch (heading.kind) {
    case "period":
      return PERIOD_RANK[heading.period];
    case "month":
      return heading.year * 12 + heading.month;
  }
}

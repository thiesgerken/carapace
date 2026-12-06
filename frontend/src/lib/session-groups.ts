import type { SessionInfo, SessionStatus } from "./types";

/** The automation a session belongs to. */
export interface SessionOwner {
  kind: "automation";
  id: string;
  name: string;
}

/** Foreground is the user's normal field of view; background sessions are alive but out of the way. */
export type SessionVisibility = "foreground" | "background";

/** What the sidebar layout reads of a session list item. */
export interface GroupableSession extends Pick<SessionInfo, "session_id" | "last_active" | "attributes"> {
  owner: SessionOwner | null;
  visibility: SessionVisibility;
  /** `failed`: the last turn failed and the user has not opened the session since. */
  status: SessionStatus & { failed: boolean };
}

/** The date groups of chats without owner; the values are the `sidebar.sections` message keys. */
export type Period = "today" | "yesterday" | "last7Days" | "last30Days" | "unknownDate";

export type GroupHeading =
  | { kind: "automation"; owner: SessionOwner }
  | { kind: "period"; period: Period }
  /** `month` counts from 0, like `Date.getMonth()`. */
  | { kind: "month"; year: number; month: number };

/** What a hint says about hidden sessions. No unread: the background must not become a second inbox. */
export interface BackgroundSummary {
  count: number;
  running: boolean;
  failed: boolean;
}

export interface SessionRow<T> {
  session: T;
  /** A revealed background session, shown greyed out. */
  background: boolean;
}

export interface SessionGroup<T> {
  key: string;
  heading: GroupHeading;
  /** Foreground sessions and, when revealed, background ones, in the order of the input. */
  rows: SessionRow<T>[];
  /** All background sessions of the group, revealed or not; null when it has none. */
  background: BackgroundSummary | null;
  revealed: boolean;
  /** Background sessions a revealed group holds back beyond its limit. */
  more: number;
}

export interface SidebarLayout<T> {
  /** Pinned foreground sessions, above all groups, whatever their owner. */
  pinned: T[];
  /** Automation groups, then date groups. */
  groups: SessionGroup<T>[];
  /** Every background session, also those of groups that are not listed. */
  background: BackgroundSummary | null;
  /** Keys of every group with background sessions, listed or not: what "Show all" reveals. */
  backgroundGroups: string[];
}

/** Revealed groups by key, each with how many background sessions it shows. */
export type Reveal = ReadonlyMap<string, number>;

/** Background sessions a group reveals at once, so "Show all" does not dump dozens of rows. */
export const REVEAL_STEP = 5;

type DateHeading = Exclude<GroupHeading, { kind: "automation" }>;

/**
 * What the sidebar shows of the (unarchived) sessions: automation groups ordered by their latest foreground activity,
 * then the date groups of chats without owner. A group is listed when it has a foreground session (pinned ones
 * included, though they sit on top) or is revealed.
 */
export function layoutSidebar<T extends GroupableSession>(sessions: readonly T[], reveal: Reveal, now: Date): SidebarLayout<T> {
  const live = sessions.filter((session) => !session.attributes.archived);
  const members = [...Map.groupBy(live, (session) => groupKey(headingOf(session, now)))];
  const groups = members.flatMap(([key, group]) => {
    const built = buildGroup(key, headingOf(group[0], now), group, reveal);
    return built ? [{ group: built, latest: latestForeground(group) }] : [];
  });
  const automations = groups
    .filter(({ group }) => group.heading.kind === "automation")
    .toSorted((a, b) => b.latest - a.latest)
    .map(({ group }) => group);
  const dates = groups
    .map(({ group }) => group)
    .filter((group): group is SessionGroup<T> & { heading: DateHeading } => group.heading.kind !== "automation")
    .toSorted((a, b) => dateRank(b.heading) - dateRank(a.heading));
  return {
    pinned: live.filter(isPinned),
    groups: [...automations, ...dates],
    background: summarize(live.filter(isBackground)),
    backgroundGroups: members.filter(([, group]) => group.some(isBackground)).map(([key]) => key),
  };
}

function isBackground(session: GroupableSession): boolean {
  return session.visibility === "background";
}

function isPinned(session: GroupableSession): boolean {
  return session.attributes.pinned && !isBackground(session);
}

function buildGroup<T extends GroupableSession>(key: string, heading: GroupHeading, members: T[], reveal: Reveal): SessionGroup<T> | null {
  const background = members.filter(isBackground);
  const limit = reveal.get(key);
  const revealed = limit !== undefined;
  const shown = new Set(background.slice(0, limit ?? 0));
  const rows = members
    .filter((session) => !isPinned(session) && (!isBackground(session) || shown.has(session)))
    .map((session) => ({ session, background: isBackground(session) }));
  // A pinned foreground session keeps its group listed for the hint, but a group with nothing to show is not listed.
  const hasForeground = background.length < members.length;
  if (!revealed && !(hasForeground && (rows.length > 0 || background.length > 0))) return null;
  return {
    key,
    heading,
    rows,
    background: summarize(background),
    revealed,
    more: revealed ? background.length - shown.size : 0,
  };
}

function summarize(sessions: GroupableSession[]): BackgroundSummary | null {
  if (sessions.length === 0) return null;
  return {
    count: sessions.length,
    running: sessions.some((session) => session.status.running),
    failed: sessions.some((session) => session.status.failed),
  };
}

/** Groups that are only listed because they are revealed have no foreground session and go last; ties keep the input order. */
function latestForeground(members: GroupableSession[]): number {
  const times = members.filter((session) => !isBackground(session)).map((session) => Date.parse(session.last_active));
  return Math.max(Number.MIN_SAFE_INTEGER, ...times.filter((time) => !Number.isNaN(time)));
}

function headingOf(session: GroupableSession, now: Date): GroupHeading {
  return session.owner ? { kind: "automation", owner: session.owner } : dateHeading(session.last_active, now);
}

function groupKey(heading: GroupHeading): string {
  switch (heading.kind) {
    case "automation":
      return `automation:${heading.owner.id}`;
    case "period":
      return heading.period;
    case "month":
      return `${heading.year}-${heading.month}`;
  }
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

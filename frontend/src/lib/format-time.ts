/**
 * Shared timestamp formatting.
 *
 * ponytail: `sidebar.tsx` and `message.tsx` still carry their own near-identical
 * copies; fold them in here when one of them next needs a change.
 */

/**
 * Relative age ("3 days ago"), falling back to an absolute date beyond a week
 * where "52 weeks ago" stops being useful. Returns "" for unparseable input.
 */
export function formatRelativeTime(
  iso: string,
  locale: string,
  now: number,
  justNowLabel: string,
): string {
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) return "";

  const diff = now - parsed;
  if (diff < 60_000) return justNowLabel;

  const formatter = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
  if (diff < 3_600_000) return formatter.format(-Math.floor(diff / 60_000), "minute");
  if (diff < 86_400_000) return formatter.format(-Math.floor(diff / 3_600_000), "hour");
  if (diff < 604_800_000) return formatter.format(-Math.floor(diff / 86_400_000), "day");

  return new Intl.DateTimeFormat(locale, { day: "2-digit", month: "2-digit", year: "numeric" }).format(parsed);
}

/** Full date and time, for tooltips. Returns "" for unparseable input. */
export function formatAbsoluteTime(iso: string, locale: string): string {
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) return "";
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(parsed);
}

/** Calendar days in the local time zone, which is what "today" and "tomorrow" mean to the user. */
function dayNumber(time: number): number {
  const date = new Date(time);
  return Math.floor(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / 86_400_000);
}

/**
 * A coming time as the user reads it: "today 07:00", "tomorrow 07:00", the weekday within a week, then the date.
 * Returns "" for unparseable input.
 */
export function formatUpcomingTime(iso: string, locale: string, now: number): string {
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) return "";
  const time = new Intl.DateTimeFormat(locale, { timeStyle: "short" }).format(parsed);
  const days = dayNumber(parsed) - dayNumber(now);
  if (days <= 1) return `${new Intl.RelativeTimeFormat(locale, { numeric: "auto" }).format(Math.max(days, 0), "day")} ${time}`;
  if (days < 7) return `${new Intl.DateTimeFormat(locale, { weekday: "short" }).format(parsed)} ${time}`;
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(parsed);
}

/** Whether *locale* writes times on a 24-hour clock ("07:00") rather than with AM/PM. */
export function uses24HourClock(locale: string): boolean {
  const { hourCycle } = new Intl.DateTimeFormat(locale, { hour: "numeric" }).resolvedOptions();
  return hourCycle === "h23" || hourCycle === "h24";
}

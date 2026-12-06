import type { SessionInfo } from "./types";

/** *loaded* with the next page after it. A session that moved up between two pages is on both: it shows once. */
export function appendPage(loaded: readonly SessionInfo[], page: readonly SessionInfo[]): SessionInfo[] {
  const known = new Set(loaded.map((session) => session.session_id));
  return [...loaded, ...page.filter((session) => !known.has(session.session_id))];
}

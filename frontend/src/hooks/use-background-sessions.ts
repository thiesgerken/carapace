"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fetchBackgroundSummary, listBackgroundSessions } from "@/lib/api";
import { backgroundKey, REVEAL_STEP, type BackgroundGroupSummary, type Reveal } from "@/lib/session-groups";
import type { SessionInfo } from "@/lib/types";
import { useDebounced } from "./use-debounced";

/** A busy background worker pushes a row on every status change; its summary is refetched at most this often. */
const SUMMARY_REFRESH_MS = 1_000;

interface LoadedPages {
  sessions: SessionInfo[];
  cursor: string | null;
}

export interface BackgroundSessions {
  summaries: BackgroundGroupSummary[];
  /** The loaded background sessions of every revealed hint, as `layoutSidebar` takes them. */
  reveal: Reveal<SessionInfo>;
  /** Reveals a hint's background sessions, or loads its next page when it already shows some. */
  showMore: (key: string) => void;
  hide: (key: string) => void;
  showAll: (keys: readonly string[]) => void;
  hideAll: () => void;
  /** A pushed or changed session row: updates the revealed pages and refetches the summaries when they may change. */
  noteSession: (session: SessionInfo, previous: SessionInfo | undefined) => void;
  /** Refetches the summaries, e.g. after the session list was reloaded. */
  refresh: () => void;
}

/**
 * The background side of the session list: the server's summaries and the pages of every revealed hint. The paged
 * session list carries foreground sessions only, so this is the one place that loads background sessions.
 */
export function useBackgroundSessions(server: string, token: string, enabled: boolean): BackgroundSessions {
  const [summaries, setSummaries] = useState<BackgroundGroupSummary[]>([]);
  const [pages, setPages] = useState<ReadonlyMap<string, LoadedPages>>(new Map());
  // Read by the callbacks, which stay stable across renders.
  const pagesRef = useRef(pages);
  const summariesRef = useRef(summaries);
  useEffect(() => {
    pagesRef.current = pages;
    summariesRef.current = summaries;
  }, [pages, summaries]);

  const [summaryRequest, setSummaryRequest] = useState(0);
  const debouncedRequest = useDebounced(summaryRequest, SUMMARY_REFRESH_MS, SUMMARY_REFRESH_MS);
  const refresh = useCallback(() => setSummaryRequest((request) => request + 1), []);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    void fetchBackgroundSummary(server, token)
      .then((loaded) => {
        if (!cancelled) setSummaries(loaded);
      })
      .catch(() => {
        // The hints keep their last state; the next push or reload fetches again.
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedRequest, enabled, server, token]);

  const loadPage = useCallback((key: string) => {
    const summary = summariesRef.current.find((entry) => backgroundKey(entry.owner) === key);
    if (!summary) return;
    const cursor = pagesRef.current.get(key)?.cursor ?? null;
    void listBackgroundSessions(server, token, summary.owner, { limit: REVEAL_STEP, cursor })
      .then((page) => {
        setPages((current) => {
          const loaded = current.get(key);
          // Hidden again while loading.
          if (!loaded) return current;
          const known = new Set(loaded.sessions.map((session) => session.session_id));
          const next = new Map(current);
          next.set(key, {
            sessions: [...loaded.sessions, ...page.items.filter((session) => !known.has(session.session_id))],
            cursor: page.next_cursor ?? null,
          });
          return next;
        });
      })
      .catch(() => {
        // The hint stays revealed with what it has; "more" tries again.
      });
  }, [server, token]);

  const showMore = useCallback((key: string) => {
    if (!pagesRef.current.has(key)) {
      setPages((current) => new Map(current).set(key, { sessions: [], cursor: null }));
    }
    loadPage(key);
  }, [loadPage]);

  const hide = useCallback((key: string) => {
    setPages((current) => {
      const next = new Map(current);
      next.delete(key);
      return next;
    });
  }, []);

  const showAll = useCallback((keys: readonly string[]) => {
    for (const key of keys) {
      if (!pagesRef.current.has(key)) showMore(key);
    }
  }, [showMore]);

  const hideAll = useCallback(() => setPages(new Map()), []);

  const noteSession = useCallback((session: SessionInfo, previous: SessionInfo | undefined) => {
    const background = session.visibility === "background" && !session.attributes.archived;
    if (session.visibility === "background" || !previous || previous.visibility === "background") refresh();
    setPages((current) => {
      const key = backgroundKey(session.owner);
      let changed = false;
      const next = new Map<string, LoadedPages>();
      for (const [pageKey, loaded] of current) {
        const kept = loaded.sessions.filter((entry) => entry.session_id !== session.session_id);
        const belongs = background && pageKey === key;
        // Newest first, like a fresh page: a session that just moved back is the most recent one.
        const sessions = belongs ? [session, ...kept] : kept;
        changed ||= belongs || kept.length !== loaded.sessions.length;
        next.set(pageKey, { ...loaded, sessions });
      }
      return changed ? next : current;
    });
  }, [refresh]);

  const reveal = useMemo(
    () => new Map([...pages].map(([key, loaded]) => [key, loaded.sessions])) as Reveal<SessionInfo>,
    [pages],
  );

  return useMemo(
    () => ({ summaries, reveal, showMore, hide, showAll, hideAll, noteSession, refresh }),
    [summaries, reveal, showMore, hide, showAll, hideAll, noteSession, refresh],
  );
}

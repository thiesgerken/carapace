"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { listOwnerSessions } from "@/lib/api";
import { appendPage } from "@/lib/session-pages";
import type { SessionInfo, SessionOwner } from "@/lib/types";

interface OwnerSessionsPage {
  sessions: SessionInfo[];
  cursor: string | null;
  error: string | null;
  /** Which load this is: a page answered for an earlier owner or reload is dropped. */
  generation: number;
}

/**
 * An owner's sessions from the server, in both visibilities, a page at a time (null: chats without owner; undefined:
 * load nothing). Not the sidebar's list: that one holds only the foreground pages loaded so far. *reloadKey* starts
 * over from the first page when it changes.
 */
export function useOwnerSessions(
  server: string,
  token: string,
  owner: Pick<SessionOwner, "kind" | "id"> | null | undefined,
  options: { limit: number; includeArchived: boolean },
  reloadKey = 0,
): { sessions: SessionInfo[]; hasMore: boolean; error: string | null; loadMore: () => Promise<void> } {
  const [page, setPage] = useState<OwnerSessionsPage>({ sessions: [], cursor: null, error: null, generation: 0 });
  const enabled = owner !== undefined;
  const ownerKind = owner?.kind;
  const ownerId = owner?.id;
  const { limit, includeArchived } = options;

  // Read by loadMore, which stays stable across renders.
  const pageRef = useRef(page);
  useEffect(() => {
    pageRef.current = page;
  }, [page]);
  const generationRef = useRef(0);
  // The load that has a next page out: one at a time, or a second click on "Load more" would append it twice.
  const inFlightRef = useRef<number | null>(null);

  const fetchPage = useCallback(
    (cursor: string | null) => {
      const which = ownerKind && ownerId ? { kind: ownerKind, id: ownerId } : null;
      return listOwnerSessions(server, token, which, { limit, includeArchived, cursor });
    },
    [server, token, ownerKind, ownerId, limit, includeArchived],
  );

  useEffect(() => {
    const generation = ++generationRef.current;
    const fresh = { sessions: [], cursor: null, error: null, generation };
    // Ahead of the next render, so a "Load more" in between belongs to this load, not the previous one.
    pageRef.current = fresh;
    setPage(fresh);
    if (!enabled) return;
    fetchPage(null)
      .then((result) => {
        setPage((current) =>
          current.generation === generation
            ? { ...current, sessions: result.items, cursor: result.next_cursor ?? null }
            : current,
        );
      })
      .catch((error: unknown) => {
        setPage((current) =>
          current.generation === generation
            ? { ...current, error: error instanceof Error ? error.message : String(error) }
            : current,
        );
      });
  }, [fetchPage, enabled, reloadKey]);

  const loadMore = useCallback(async () => {
    const { cursor, generation } = pageRef.current;
    if (cursor === null || inFlightRef.current === generation) return;
    inFlightRef.current = generation;
    try {
      const result = await fetchPage(cursor);
      setPage((current) =>
        current.generation === generation
          ? {
              ...current,
              sessions: appendPage(current.sessions, result.items),
              cursor: result.next_cursor ?? null,
              error: null,
            }
          : current,
      );
    } catch (error) {
      setPage((current) =>
        current.generation === generation
          ? { ...current, error: error instanceof Error ? error.message : String(error) }
          : current,
      );
    } finally {
      if (inFlightRef.current === generation) inFlightRef.current = null;
    }
  }, [fetchPage]);

  return { sessions: page.sessions, hasMore: page.cursor !== null, error: page.error, loadMore };
}

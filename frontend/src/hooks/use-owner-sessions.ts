"use client";

import { useCallback, useEffect, useState } from "react";
import { listOwnerSessions } from "@/lib/api";
import type { SessionInfo, SessionOwner } from "@/lib/types";

interface OwnerSessionsPage {
  sessions: SessionInfo[];
  cursor: string | null;
  error: string | null;
}

const EMPTY: OwnerSessionsPage = { sessions: [], cursor: null, error: null };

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
  const [page, setPage] = useState<OwnerSessionsPage>(EMPTY);
  const enabled = owner !== undefined;
  const ownerKind = owner?.kind;
  const ownerId = owner?.id;
  const { limit, includeArchived } = options;

  const fetchPage = useCallback(
    (cursor: string | null) => {
      const which = ownerKind && ownerId ? { kind: ownerKind, id: ownerId } : null;
      return listOwnerSessions(server, token, which, { limit, includeArchived, cursor });
    },
    [server, token, ownerKind, ownerId, limit, includeArchived],
  );

  useEffect(() => {
    if (!enabled) {
      setPage(EMPTY);
      return;
    }
    let cancelled = false;
    fetchPage(null)
      .then((result) => {
        if (!cancelled) setPage({ sessions: result.items, cursor: result.next_cursor ?? null, error: null });
      })
      .catch((error: unknown) => {
        if (!cancelled) setPage({ ...EMPTY, error: error instanceof Error ? error.message : String(error) });
      });
    return () => {
      cancelled = true;
    };
  }, [fetchPage, enabled, reloadKey]);

  const loadMore = useCallback(async () => {
    if (page.cursor === null) return;
    try {
      const result = await fetchPage(page.cursor);
      setPage((current) => ({
        sessions: [...current.sessions, ...result.items],
        cursor: result.next_cursor ?? null,
        error: null,
      }));
    } catch (error) {
      setPage((current) => ({ ...current, error: error instanceof Error ? error.message : String(error) }));
    }
  }, [fetchPage, page.cursor]);

  return { sessions: page.sessions, hasMore: page.cursor !== null, error: page.error, loadMore };
}

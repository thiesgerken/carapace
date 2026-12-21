"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import {
  AUTH_REQUIRED_EVENT,
  createSession,
  deleteSession,
  getCurrentUser,
  getSandboxGit,
  getSandboxUsage,
  getServerMeta,
  getSession,
  listSessions,
  logout,
  moveSession,
  sessionEventsUrl,
  updateSession,
  type AuthUserInfo,
} from "@/lib/api";
import { type NewSessionOptions } from "@/components/new-session-button";
import { useBackgroundSessions, type BackgroundSessions } from "@/hooks/use-background-sessions";
import { overlayArchiving, useDelayedArchive, type DelayedArchive } from "@/hooks/use-delayed-archive";
import { useWebSocket } from "@/hooks/use-websocket";
import {
  clearChatDraft,
  clearConnection,
  getServer,
  getShowArchivedSessionsPreference,
  getToken,
  hasConnection,
  saveConnection,
  saveShowArchivedSessionsPreference,
} from "@/lib/storage";
import type { AutomationRunNotice, SandboxUsage, SessionInfo, SessionUpserted, SessionVisibility } from "@/lib/types";
import { useTranslations } from "next-intl";

const SESSION_PAGE_SIZE = 50;

function sandboxTimestampValue(sandbox: SessionInfo["sandbox"] | null | undefined): number {
  const updatedAt = sandbox?.updated_at;
  if (!updatedAt) return 0;
  const value = Date.parse(updatedAt);
  return Number.isNaN(value) ? 0 : value;
}

function mergeSessions(
  current: SessionInfo[],
  incoming: SessionInfo[],
  pending: Map<string, SessionInfo["sandbox"]>,
): SessionInfo[] {
  const merged = new Map(current.map((session) => [session.session_id, session]));
  for (const session of incoming) {
    const existing = merged.get(session.session_id);
    const pendingSandbox = pending.get(session.session_id);
    const freshestSandbox = [session.sandbox, existing?.sandbox, pendingSandbox].reduce<SessionInfo["sandbox"]>(
      (freshest, candidate) =>
        sandboxTimestampValue(candidate) > sandboxTimestampValue(freshest) ? candidate : freshest,
      session.sandbox,
    );
    const mergedSession = existing ? { ...existing, ...session } : session;
    merged.set(
      session.session_id,
      freshestSandbox === mergedSession.sandbox
        ? mergedSession
        : { ...mergedSession, sandbox: freshestSandbox },
    );
  }
  return sortSessions([...merged.values()]);
}

/** A pushed session row, merged in like a loaded one; dropped when the list hides its archive state. */
export function upsertSession(
  current: SessionInfo[],
  session: SessionInfo,
  pending: Map<string, SessionInfo["sandbox"]>,
  showArchivedSessions: boolean,
): SessionInfo[] {
  if (session.attributes.archived && !showArchivedSessions) {
    return current.filter((entry) => entry.session_id !== session.session_id);
  }
  return mergeSessions(current, [session], pending);
}

function compareSessions(left: SessionInfo, right: SessionInfo): number {
  if (left.attributes.pinned !== right.attributes.pinned) {
    return left.attributes.pinned ? -1 : 1;
  }

  const leftTime = Date.parse(left.last_active);
  const rightTime = Date.parse(right.last_active);
  const normalizedLeft = Number.isNaN(leftTime) ? 0 : leftTime;
  const normalizedRight = Number.isNaN(rightTime) ? 0 : rightTime;
  if (normalizedLeft !== normalizedRight) {
    return normalizedRight - normalizedLeft;
  }

  return left.session_id.localeCompare(right.session_id);
}

function sortSessions(sessions: SessionInfo[]): SessionInfo[] {
  return [...sessions].sort(compareSessions);
}

export interface AutomationRunListener {
  onRun: (notice: AutomationRunNotice) => void;
  /** Every session change the socket pushes: a run's session may have been titled. */
  onSession?: (session: SessionInfo) => void;
  onResync: () => void;
}

export interface AppShell {
  connected: boolean;
  server: string;
  token: string;
  currentUser: AuthUserInfo | null;
  onRefreshCurrentUser: () => void;
  isAdmin: boolean;
  serverVersion: string | null;
  sessions: SessionInfo[];
  sandboxUsage: SandboxUsage | null;
  activeSessionId: string | null;
  activeSession: SessionInfo | null;
  showArchivedSessions: boolean;
  loading: boolean;
  hasMore: boolean;
  loadingMore: boolean;
  onConnect: (user: AuthUserInfo) => void;
  onDisconnect: () => void;
  onSelectSession: (id: string) => void;
  /** Resolves to the created session, or null when creating it failed. */
  onNewSession: (options?: NewSessionOptions) => Promise<SessionInfo | null>;
  onOpenAutomationSettings: (automationId: string) => void;
  /**
   * Run notices from the session events socket. `onResync` fires when the socket opened again: notices sent
   * while it was down are lost, so a listener reloads. Returns the unsubscribe.
   */
  subscribeAutomationRuns: (listener: AutomationRunListener) => () => void;
  onShowArchivedSessionsChange: (showArchivedSessions: boolean) => void;
  onUpdateSessionAttributes: (
    id: string,
    attributes: NonNullable<Parameters<typeof updateSession>[3]["attributes"]>,
  ) => Promise<SessionInfo>;
  /** Archiving waits for an undo first (see `pendingArchive`); settles once the change reached the server or was undone. */
  onSetSessionArchived: (id: string, archived: boolean) => Promise<void>;
  /** The archive waiting for an undo, if any. Its session already shows as archived. */
  pendingArchive: Pick<DelayedArchive, "undo" | "commitNow"> | null;
  /** Sessions to show as archived although the server doesn't know yet; `sessions` already does. */
  archivingSessionIds: readonly string[];
  /** The last archive request failed, and the user hasn't dismissed that yet. */
  archiveFailed: boolean;
  onDismissArchiveFailure: () => void;
  onDeleteSession: (id: string, options?: { skipUnpushedWarning?: boolean }) => Promise<void>;
  onForkSession: (session: SessionInfo) => void;
  onLoadMore: () => void;
  onSessionUpdate: (session: SessionInfo) => void;
  /** The background summaries and revealed pages next to the foreground list in `sessions`. */
  background: BackgroundSessions;
  onMoveSession: (id: string, visibility: SessionVisibility) => Promise<SessionInfo>;
  onTitleUpdate: (sessionId: string, title: string) => void;
  onBudgetUpdate: (sessionId: string, budget: SessionInfo["budget"]) => void;
  onSandboxUpdate: (sessionId: string, sandbox: SessionInfo["sandbox"]) => void;
}

const AppShellContext = createContext<AppShell | null>(null);

// Apart from AppShell, so the session header can offer the drawer without needing the whole shell (or a
// fake one in tests): null outside the app chrome.
const OpenSidebarContext = createContext<(() => void) | null>(null);

/** Provides how to open the sidebar drawer on phones. */
export const OpenSidebarProvider = OpenSidebarContext.Provider;

/** Opens the sidebar drawer on phones; null outside the app chrome. */
export function useOpenSidebar(): (() => void) | null {
  return useContext(OpenSidebarContext);
}

export function useAppShell(): AppShell {
  const value = useContext(AppShellContext);
  if (!value) {
    throw new Error("useAppShell must be used within an AppShellProvider");
  }
  return value;
}

type ConnectionState = {
  connected: boolean;
  server: string;
  token: string;
};

function loadStoredConnection(): ConnectionState {
  if (!hasConnection()) {
    return { connected: false, server: "", token: "" };
  }
  return { connected: true, server: getServer(), token: getToken() };
}

export function AppShellProvider({ children }: { children: ReactNode }) {
  const t = useTranslations();
  const router = useRouter();
  const searchParams = useSearchParams();
  const activeSessionId = searchParams.get("session");
  // Read after an archive or delete request: the user may have opened another session while it ran.
  const activeSessionIdRef = useRef(activeSessionId);
  useEffect(() => {
    activeSessionIdRef.current = activeSessionId;
  }, [activeSessionId]);

  const [connection, setConnection] = useState<ConnectionState>({ connected: false, server: "", token: "" });
  const [currentUser, setCurrentUser] = useState<AuthUserInfo | null>(null);
  const [serverVersion, setServerVersion] = useState<string | null>(null);
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [sandboxUsage, setSandboxUsage] = useState<SandboxUsage | null>(null);
  const [showArchivedSessions, setShowArchivedSessionsState] = useState(false);
  const [refreshingSessions, setRefreshingSessions] = useState(false);
  const [loadingMoreSessions, setLoadingMoreSessions] = useState(false);
  const [creatingSession, setCreatingSession] = useState(false);
  const [sessionListInitialized, setSessionListInitialized] = useState(false);
  const [sessionListCursor, setSessionListCursor] = useState<string | null>(null);
  const [sessionListHasMore, setSessionListHasMore] = useState(false);
  const refreshRequestIdRef = useRef(0);
  const loadingMoreSessionsRef = useRef(false);
  const failedLoadMoreCursorRef = useRef<string | null>(null);
  const pendingSandboxUpdatesRef = useRef(new Map<string, SessionInfo["sandbox"]>());
  // The rows as they were before a push, which decides whether the background summaries may have changed.
  const sessionsRef = useRef(sessions);
  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);

  const { connected, server, token } = connection;
  const isAdmin = currentUser?.roles.includes("admin") ?? false;
  const loading = creatingSession || refreshingSessions;
  const hasActiveSessionLoaded = activeSessionId != null
    && sessions.some((session) => session.session_id === activeSessionId);

  useEffect(() => {
    // Defer to avoid synchronous setState in effect body.
    const timer = setTimeout(() => {
      const nextConnection = loadStoredConnection();
      const nextShowArchivedSessions = getShowArchivedSessionsPreference();
      setConnection((current) => {
        if (
          current.connected === nextConnection.connected
          && current.server === nextConnection.server
          && current.token === nextConnection.token
        ) {
          return current;
        }
        return nextConnection;
      });
      setShowArchivedSessionsState((current) =>
        current === nextShowArchivedSessions ? current : nextShowArchivedSessions,
      );
    }, 0);

    return () => {
      clearTimeout(timer);
    };
  }, []);

  const loadInitialSessions = useCallback(async (
    srv: string,
    tok: string,
    includeArchived: boolean,
  ) => {
    if (!srv || !tok) return;

    const requestId = ++refreshRequestIdRef.current;
    setRefreshingSessions(true);
    setSessionListInitialized(false);
    loadingMoreSessionsRef.current = false;
    failedLoadMoreCursorRef.current = null;
    setLoadingMoreSessions(false);

    try {
      const page = await listSessions(srv, tok, {
        includeArchived,
        includeMessageCount: true,
        limit: SESSION_PAGE_SIZE,
      });

      if (requestId !== refreshRequestIdRef.current) return;

      setSessions(mergeSessions([], page.items, pendingSandboxUpdatesRef.current));
      setSessionListCursor(page.next_cursor ?? null);
      setSessionListHasMore(page.has_more);
      failedLoadMoreCursorRef.current = null;
    } catch {
      // If sessions fail to load, connection might be stale
    } finally {
      if (requestId === refreshRequestIdRef.current) {
        setRefreshingSessions(false);
        setSessionListInitialized(true);
      }
    }
  }, []);

  useEffect(() => {
    if (!connected) return;

    const timer = setTimeout(() => {
      void loadInitialSessions(server, token, showArchivedSessions);
    }, 0);

    return () => {
      clearTimeout(timer);
    };
  }, [connected, loadInitialSessions, server, showArchivedSessions, token]);

  // Sandboxes appear when a session first starts one and vanish on delete, archive or wipe.
  // None of that reloads the session list, so the usage is fetched on its own after each.
  const refreshSandboxUsage = useCallback(() => {
    if (!server || !token) return;
    void getSandboxUsage(server, token)
      .then(setSandboxUsage)
      .catch(() => setSandboxUsage(null));
  }, [server, token]);

  useEffect(() => {
    if (connected) refreshSandboxUsage();
  }, [connected, refreshSandboxUsage]);

  // Settings that change the user's own config (agent name, icon) have to land in the
  // shell too, or the sidebar and favicon keep rendering the pre-save values.
  const onRefreshCurrentUser = useCallback(() => {
    if (!connected || !server) {
      setCurrentUser(null);
      return;
    }
    void getCurrentUser(server)
      .then(setCurrentUser)
      .catch(() => setCurrentUser(null));
  }, [connected, server]);

  useEffect(() => {
    let cancelled = false;
    const timer = setTimeout(() => {
      if (!connected || !server) {
        if (!cancelled) setCurrentUser(null);
        return;
      }

      void getCurrentUser(server)
        .then((user) => {
          if (!cancelled) setCurrentUser(user);
        })
        .catch(() => {
          if (!cancelled) setCurrentUser(null);
        });
    }, 0);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [connected, server, token]);

  const requireLogin = useCallback(() => {
    refreshRequestIdRef.current += 1;
    loadingMoreSessionsRef.current = false;
    failedLoadMoreCursorRef.current = null;
    pendingSandboxUpdatesRef.current.clear();
    setCurrentUser(null);
    setSandboxUsage(null);
    setRefreshingSessions(false);
    setLoadingMoreSessions(false);
    setSessionListInitialized(false);
    setConnection({ connected: false, server: "", token: "" });
    setServerVersion(null);
    setSessions([]);
    setSessionListCursor(null);
    setSessionListHasMore(false);
    router.replace("/");
  }, [router]);

  useEffect(() => {
    window.addEventListener(AUTH_REQUIRED_EVENT, requireLogin);
    return () => {
      window.removeEventListener(AUTH_REQUIRED_EVENT, requireLogin);
    };
  }, [requireLogin]);

  useEffect(() => {
    let cancelled = false;
    const timer = setTimeout(() => {
      if (!connected || !server || !token) {
        if (!cancelled) {
          setServerVersion(null);
        }
        return;
      }

      void getServerMeta(server, token)
        .then((meta) => {
          if (!cancelled) {
            setServerVersion(meta.version);
          }
        })
        .catch(() => {
          if (!cancelled) {
            setServerVersion(null);
          }
        });
    }, 0);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [connected, server, token]);

  const onLoadMore = useCallback(async () => {
    if (
      !server
      || !token
      || refreshingSessions
      || loadingMoreSessionsRef.current
      || !sessionListHasMore
      || !sessionListCursor
      || failedLoadMoreCursorRef.current === sessionListCursor
    ) {
      return;
    }

    const requestId = refreshRequestIdRef.current;
    loadingMoreSessionsRef.current = true;
    setLoadingMoreSessions(true);

    try {
      const page = await listSessions(server, token, {
        includeArchived: showArchivedSessions,
        includeMessageCount: true,
        limit: SESSION_PAGE_SIZE,
        cursor: sessionListCursor,
      });

      if (requestId !== refreshRequestIdRef.current) return;

      setSessions((current) => mergeSessions(current, page.items, pendingSandboxUpdatesRef.current));
      setSessionListCursor(page.next_cursor ?? null);
      setSessionListHasMore(page.has_more);
      failedLoadMoreCursorRef.current = null;
    } catch {
      failedLoadMoreCursorRef.current = sessionListCursor;
    } finally {
      if (requestId === refreshRequestIdRef.current) {
        loadingMoreSessionsRef.current = false;
        setLoadingMoreSessions(false);
      }
    }
  }, [refreshingSessions, server, sessionListCursor, sessionListHasMore, showArchivedSessions, token]);

  // Status changes of every session (a reply, a turn starting, an approval) arrive here. Every open of
  // the socket reloads the list: whatever was pushed before it opened, or while it was down, is lost.
  const background = useBackgroundSessions(server, token, connected);
  const { noteSession: noteBackgroundSession, refresh: refreshBackground, hideAll: hideAllBackground } = background;
  const automationRunListenersRef = useRef(new Set<AutomationRunListener>());
  const subscribeAutomationRuns = useCallback((listener: AutomationRunListener) => {
    automationRunListenersRef.current.add(listener);
    return () => {
      automationRunListenersRef.current.delete(listener);
    };
  }, []);
  const onSessionUpserted = useCallback((event: SessionUpserted) => {
    const previous = sessionsRef.current.find((entry) => entry.session_id === event.session.session_id);
    noteBackgroundSession(event.session, previous);
    setSessions((current) =>
      upsertSession(current, event.session, pendingSandboxUpdatesRef.current, showArchivedSessions),
    );
  }, [noteBackgroundSession, showArchivedSessions]);
  // Pushes missed while the socket was down may have changed revealed rows too: they start over hidden.
  const reloadSessions = useCallback(() => {
    void loadInitialSessions(server, token, showArchivedSessions);
    hideAllBackground();
    refreshBackground();
    for (const listener of automationRunListenersRef.current) listener.onResync();
  }, [hideAllBackground, loadInitialSessions, refreshBackground, server, showArchivedSessions, token]);
  const onSessionEvent = useCallback((event: SessionUpserted | AutomationRunNotice) => {
    if (event.type === "automation_run") {
      for (const listener of automationRunListenersRef.current) listener.onRun(event);
      return;
    }
    onSessionUpserted(event);
    for (const listener of automationRunListenersRef.current) listener.onSession?.(event.session);
  }, [onSessionUpserted]);
  useWebSocket<SessionUpserted | AutomationRunNotice>(
    server,
    token,
    connected ? sessionEventsUrl(server) : null,
    onSessionEvent,
    undefined,
    undefined,
    reloadSessions,
  );

  const onShowArchivedSessionsChange = useCallback((nextShowArchivedSessions: boolean) => {
    saveShowArchivedSessionsPreference(nextShowArchivedSessions);
    setShowArchivedSessionsState(nextShowArchivedSessions);
  }, []);

  // Hydrate an active session that isn't in the loaded page yet (deep link).
  useEffect(() => {
    if (!connected || !activeSessionId || !sessionListInitialized || hasActiveSessionLoaded) return;

    let cancelled = false;
    const requestId = refreshRequestIdRef.current;
    const timer = setTimeout(() => {
      void getSession(server, token, activeSessionId)
        .then((session) => {
          if (cancelled || requestId !== refreshRequestIdRef.current) return;
          setSessions((current) => mergeSessions(current, [session], pendingSandboxUpdatesRef.current));
        })
        .catch(() => {
          // Leave the active id alone; ChatView surfaces session-specific failures if needed.
        });
    }, 0);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [activeSessionId, connected, hasActiveSessionLoaded, server, sessionListInitialized, token]);

  const onConnect = useCallback((user: AuthUserInfo) => {
    const srv = getServer();
    refreshRequestIdRef.current += 1;
    loadingMoreSessionsRef.current = false;
    failedLoadMoreCursorRef.current = null;
    pendingSandboxUpdatesRef.current.clear();
    setRefreshingSessions(false);
    setLoadingMoreSessions(false);
    setSessionListInitialized(false);
    setSessions([]);
    setSessionListCursor(null);
    setSessionListHasMore(false);
    saveConnection(user.username);
    setCurrentUser(user);
    setConnection({ connected: true, server: srv, token: user.username });
  }, []);

  const onDisconnect = useCallback(() => {
    if (server) {
      void logout(server).catch(() => undefined);
    }
    clearConnection();
    requireLogin();
  }, [requireLogin, server]);

  const onNewSession = useCallback(async (options: NewSessionOptions = {}) => {
    setCreatingSession(true);
    try {
      const session = await createSession(server, token, options);
      setSessions((prev) => sortSessions([session, ...prev]));
      router.push(`/?session=${session.session_id}`);
      return session;
    } catch {
      // handled in UI
      return null;
    } finally {
      setCreatingSession(false);
    }
  }, [router, server, token]);

  const onDeleteSession = useCallback(async (id: string, options?: { skipUnpushedWarning?: boolean }) => {
    // Warn about unpushed sandbox commits. The backend status check never boots
    // a stopped sandbox (returns running=false / no counts), so we ask it
    // directly rather than trusting the possibly-stale cached row snapshot.
    // Shift+click (skipUnpushedWarning) skips this, matching the confirm skip.
    if (!options?.skipUnpushedWarning) {
      try {
        const git = await getSandboxGit(server, token, id, { fetch: false });
        const ahead = git.running && git.upstream ? (git.ahead ?? 0) : 0;
        if (ahead > 0 && !window.confirm(t("sidebar.confirm.deleteUnpushed", { count: ahead }))) {
          return;
        }
      } catch {
        // status check failed — fall through and delete
      }
    }
    try {
      await deleteSession(server, token, id);
      clearChatDraft(id);
      pendingSandboxUpdatesRef.current.delete(id);
      setSessions((prev) => prev.filter((s) => s.session_id !== id));
      refreshSandboxUsage();
      if (activeSessionIdRef.current === id) {
        router.push("/");
      }
    } catch {
      // deletion failed silently
    }
  }, [refreshSandboxUsage, router, server, t, token]);

  const onUpdateSessionAttributes = useCallback(async (
    id: string,
    attributes: NonNullable<Parameters<typeof updateSession>[3]["attributes"]>,
  ) => {
    const updated = await updateSession(server, token, id, { attributes });
    pendingSandboxUpdatesRef.current.delete(id);
    setSessions((prev) => sortSessions(prev.map((entry) => (entry.session_id === id ? { ...entry, ...updated } : entry))));
    if (attributes.archived !== undefined) {
      refreshSandboxUsage();
    }
    if (updated.attributes.archived && activeSessionIdRef.current === id) {
      router.push("/");
    }
    return updated;
  }, [refreshSandboxUsage, router, server, token]);

  const [archiveFailed, setArchiveFailed] = useState(false);
  const onDismissArchiveFailure = useCallback(() => setArchiveFailed(false), []);
  const {
    pendingSessionId: pendingArchiveId,
    archivingSessionIds,
    schedule: scheduleArchive,
    undo: undoArchive,
    commitNow: commitArchiveNow,
    untilSent: untilArchiveSent,
  } = useDelayedArchive((id) => onUpdateSessionAttributes(id, { archived: true }).catch((error: unknown) => {
    setArchiveFailed(true);
    throw error;
  }));
  const listedSessions = useMemo(
    () => sessions.map((session) => overlayArchiving(session, archivingSessionIds)),
    [archivingSessionIds, sessions],
  );
  const activeSession = listedSessions.find((session) => session.session_id === activeSessionId) ?? null;
  const pendingArchive = useMemo(
    () => (pendingArchiveId ? { undo: undoArchive, commitNow: commitArchiveNow } : null),
    [commitArchiveNow, pendingArchiveId, undoArchive],
  );

  const onSetSessionArchived = useCallback(async (id: string, archived: boolean) => {
    if (archived) {
      setArchiveFailed(false);
      return scheduleArchive(id);
    }
    if (id === pendingArchiveId) return undoArchive();
    // Sent while the archive request still runs, the unarchive could reach the server first.
    await untilArchiveSent(id);
    await onUpdateSessionAttributes(id, { archived: false });
  }, [onUpdateSessionAttributes, pendingArchiveId, scheduleArchive, undoArchive, untilArchiveSent]);

  const onMoveSession = useCallback(async (id: string, visibility: SessionVisibility) => {
    const previous = sessionsRef.current.find((entry) => entry.session_id === id);
    const moved = await moveSession(server, token, id, visibility);
    noteBackgroundSession(moved, previous);
    setSessions((current) => mergeSessions(current, [moved], pendingSandboxUpdatesRef.current));
    return moved;
  }, [noteBackgroundSession, server, token]);

  const onSessionUpdate = useCallback((session: SessionInfo) => {
    setSessions((prev) => {
      const next = prev.map((entry) =>
        entry.session_id === session.session_id ? { ...entry, ...session } : entry,
      );
      return sortSessions(
        next.some((entry) => entry.session_id === session.session_id)
          ? next
          : [session, ...next],
      );
    });
  }, []);

  const onTitleUpdate = useCallback((sessionId: string, title: string) => {
    setSessions((prev) =>
      prev.map((s) => (s.session_id === sessionId ? { ...s, title } : s)),
    );
  }, []);

  const onBudgetUpdate = useCallback((sessionId: string, budget: SessionInfo["budget"]) => {
    setSessions((prev) =>
      prev.map((s) => (s.session_id === sessionId ? { ...s, budget } : s)),
    );
  }, []);

  const onSandboxUpdate = useCallback((sessionId: string, sandbox: SessionInfo["sandbox"]) => {
    pendingSandboxUpdatesRef.current.set(sessionId, sandbox);
    setSessions((prev) =>
      prev.map((s) => (s.session_id === sessionId ? { ...s, sandbox } : s)),
    );
    refreshSandboxUsage();
  }, [refreshSandboxUsage]);

  const onForkSession = useCallback((session: SessionInfo) => {
    onSessionUpdate(session);
    router.push(`/?session=${session.session_id}`);
  }, [onSessionUpdate, router]);

  const onSelectSession = useCallback((id: string) => {
    router.push(`/?session=${id}`);
  }, [router]);

  const onOpenAutomationSettings = useCallback((automationId: string) => {
    router.push(`/automations?automation=${encodeURIComponent(automationId)}`);
  }, [router]);

  const value = useMemo<AppShell>(() => ({
    connected,
    server,
    token,
    currentUser,
    onRefreshCurrentUser,
    isAdmin,
    serverVersion,
    sessions: listedSessions,
    sandboxUsage,
    activeSessionId,
    activeSession,
    showArchivedSessions,
    loading,
    hasMore: sessionListHasMore,
    loadingMore: loadingMoreSessions,
    onConnect,
    onDisconnect,
    onSelectSession,
    onNewSession,
    onOpenAutomationSettings,
    subscribeAutomationRuns,
    onShowArchivedSessionsChange,
    onUpdateSessionAttributes,
    onSetSessionArchived,
    pendingArchive,
    archivingSessionIds,
    archiveFailed,
    onDismissArchiveFailure,
    onDeleteSession,
    onForkSession,
    onLoadMore,
    onSessionUpdate,
    background,
    onMoveSession,
    onTitleUpdate,
    onBudgetUpdate,
    onSandboxUpdate,
  }), [
    background,
    onMoveSession,
    activeSession,
    activeSessionId,
    connected,
    currentUser,
    onRefreshCurrentUser,
    isAdmin,
    loading,
    loadingMoreSessions,
    onConnect,
    onDeleteSession,
    onDisconnect,
    onForkSession,
    onLoadMore,
    onNewSession,
    onOpenAutomationSettings,
    subscribeAutomationRuns,
    onBudgetUpdate,
    onSandboxUpdate,
    onSelectSession,
    onSessionUpdate,
    onShowArchivedSessionsChange,
    onTitleUpdate,
    onUpdateSessionAttributes,
    onSetSessionArchived,
    pendingArchive,
    archivingSessionIds,
    archiveFailed,
    onDismissArchiveFailure,
    server,
    serverVersion,
    sandboxUsage,
    listedSessions,
    sessionListHasMore,
    showArchivedSessions,
    token,
  ]);

  return <AppShellContext.Provider value={value}>{children}</AppShellContext.Provider>;
}

"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

import { getCodexStatus, getUserSettings, type AvailableModelInfo, type CodexStatusInfo } from "@/lib/api";
import { useKeyedFetch } from "@/hooks/use-keyed-fetch";
import type { SessionInfo } from "@/lib/types";

interface ChatGptConnection {
  server: string;
  token: string;
  /** Null until loaded, and when it could not be loaded (see `error`). Unknown locks nothing: the server decides. */
  status: CodexStatusInfo | null;
  error: string | null;
  setStatus: (status: CodexStatusInfo) => void;
}

const ChatGptConnectionContext = createContext<ChatGptConnection>({
  server: "",
  token: "",
  status: null,
  error: null,
  setStatus: () => undefined,
});

/** Shares the user's ChatGPT subscription status, so that model pickers unlock as soon as the settings connect one. */
export function ChatGptConnectionProvider({ server, token, children }: { server: string; token: string; children: ReactNode }) {
  const [status, setStatus] = useState<CodexStatusInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const refresh = () => {
      getCodexStatus(server, token).then(
        (next) => {
          if (!cancelled) setStatus(next);
        },
        (loadError: unknown) => {
          if (!cancelled) setError(loadError instanceof Error ? loadError.message : String(loadError));
        },
      );
    };
    refresh();
    // The subscription may have been connected in another tab or on another device.
    window.addEventListener("focus", refresh);
    return () => {
      cancelled = true;
      window.removeEventListener("focus", refresh);
    };
  }, [server, token]);

  const value = useMemo(() => ({ server, token, status, error, setStatus }), [error, server, status, token]);
  return <ChatGptConnectionContext.Provider value={value}>{children}</ChatGptConnectionContext.Provider>;
}

export function useChatGptConnection(): ChatGptConnection {
  return useContext(ChatGptConnectionContext);
}

/** Tells which models the user can't use because they run on a ChatGPT subscription the user has not connected. */
export function useModelLock(): (entry: AvailableModelInfo) => boolean {
  const { status } = useChatGptConnection();
  const disconnected = status?.connected === false;
  return useCallback((entry) => disconnected && entry.provider === "openai-codex", [disconnected]);
}

export interface LockedRole {
  role: "agent" | "sentinel";
  model: string;
}

/**
 * The roles whose model, chosen or inherited, is locked for the user. Without a session (undefined), the answer is
 * for a new one; null is a session that has not loaded yet.
 */
export function useLockedRoles(session: SessionInfo | null | undefined): LockedRole[] {
  const { server, token, status } = useChatGptConnection();
  const isLocked = useModelLock();
  const load = useCallback(() => getUserSettings(server, token), [server, token]);
  const outcome = useKeyedFetch(status?.connected === false ? server : null, load);

  if (session === null || outcome === null || !("value" in outcome)) return [];
  const { available_models: models, server_defaults: platform, settings } = outcome.value;
  // The user's own defaults are copied into a session when it starts, so an existing one inherits only the platform's.
  const chosen = session === undefined
    ? settings.default_models
    : { agent: session.agent_model_name, sentinel: session.sentinel_model_name };
  return (["agent", "sentinel"] as const)
    .map((role) => ({ role, model: chosen[role] ?? platform.models[role] }))
    .filter(({ model }) => models.some((entry) => entry.id === model && isLocked(entry)));
}

"use client";

import { useCallback, useState } from "react";

import { useKeyedFetch } from "@/hooks/use-keyed-fetch";
import { getUserSettings, type UserSettingsResponseInfo } from "@/lib/api";

function sameDefaultModels({ settings, server_defaults: platform }: UserSettingsResponseInfo): boolean {
  const own = settings.default_models;
  return (own.agent ?? platform.models.agent) === (own.sentinel ?? platform.models.sentinel);
}

/**
 * Whether changing a session's agent model also changes its sentinel model and vice versa, and a function that switches
 * it. Until the user has done that in this session, it depends on whether new sessions of theirs start with one model
 * for both.
 */
export function useModelLink(server: string, token: string, sessionId: string): [boolean, () => void] {
  const load = useCallback(() => getUserSettings(server, token), [server, token]);
  const outcome = useKeyedFetch(server, load);
  const [choice, setChoice] = useState<{ sessionId: string; linked: boolean } | null>(null);
  const linked = choice?.sessionId === sessionId
    ? choice.linked
    : outcome !== null && "value" in outcome && sameDefaultModels(outcome.value);
  return [linked, () => setChoice({ sessionId, linked: !linked })];
}

"use client";

import { useCallback } from "react";

import { useKeyedFetch } from "@/hooks/use-keyed-fetch";
import { getUserSettings, type UserDefaultModelsSettings, type UserSettingsResponseInfo } from "@/lib/api";

export interface DefaultModels {
  /** The user's own, which every new session of theirs starts with. */
  own: UserDefaultModelsSettings;
  /** Applies wherever neither the user nor the session names a model. */
  platform: UserSettingsResponseInfo["server_defaults"]["models"];
}

/** The default model of each role. Null until loaded, and if that fails. */
export function useDefaultModels(server: string, token: string): DefaultModels | null {
  const load = useCallback(() => getUserSettings(server, token), [server, token]);
  const outcome = useKeyedFetch(server, load);
  if (outcome === null || !("value" in outcome)) return null;
  return { own: outcome.value.settings.default_models, platform: outcome.value.server_defaults.models };
}

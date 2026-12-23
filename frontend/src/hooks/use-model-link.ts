"use client";

import { useState } from "react";

import type { EffectiveDefaultModels } from "@/lib/api";

/**
 * Whether changing a session's agent model also changes its sentinel model and vice versa, and a function that switches
 * it. Until the user has done that in this session, it depends on whether new sessions of theirs start with one model
 * for both.
 */
export function useModelLink(defaults: EffectiveDefaultModels | null, sessionId: string): [boolean, () => void] {
  const [choice, setChoice] = useState<{ sessionId: string; linked: boolean } | null>(null);
  const linked = choice?.sessionId === sessionId ? choice.linked : defaults !== null && defaults.agent.model === defaults.sentinel.model;
  return [linked, () => setChoice({ sessionId, linked: !linked })];
}

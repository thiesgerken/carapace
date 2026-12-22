"use client";

import { useState } from "react";

import type { DefaultModels } from "@/hooks/use-default-models";

function sameDefaultModels({ own, platform }: DefaultModels): boolean {
  return (own.agent ?? platform.agent) === (own.sentinel ?? platform.sentinel);
}

/**
 * Whether changing a session's agent model also changes its sentinel model and vice versa, and a function that switches
 * it. Until the user has done that in this session, it depends on whether new sessions of theirs start with one model
 * for both.
 */
export function useModelLink(defaults: DefaultModels | null, sessionId: string): [boolean, () => void] {
  const [choice, setChoice] = useState<{ sessionId: string; linked: boolean } | null>(null);
  const linked = choice?.sessionId === sessionId ? choice.linked : defaults !== null && sameDefaultModels(defaults);
  return [linked, () => setChoice({ sessionId, linked: !linked })];
}

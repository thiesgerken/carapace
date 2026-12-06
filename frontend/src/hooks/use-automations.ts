"use client";

import { useCallback, useEffect, useState } from "react";
import type { AutomationRunListener } from "@/components/app-shell-context";
import { listAutomations } from "@/lib/api";
import type { Automation } from "@/lib/types";

export interface Automations {
  /** Null until the first load answered. */
  automations: Automation[] | null;
  error: string | null;
  /** Puts an automation the server answered with in place of its old version, or adds it. */
  upsert: (automation: Automation) => void;
  remove: (automationId: string) => void;
}

/**
 * The user's automations with their run summaries, kept current by the run notices: a notice carries the
 * automation's whole summary, so the card swaps it instead of working out the change itself.
 */
export function useAutomations(
  server: string,
  token: string,
  subscribeAutomationRuns: (listener: AutomationRunListener) => () => void,
): Automations {
  const [automations, setAutomations] = useState<Automation[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadRequest, setLoadRequest] = useState(0);

  useEffect(() => {
    let cancelled = false;
    listAutomations(server, token)
      .then((response) => {
        if (cancelled) return;
        setAutomations(response.automations);
        setError(null);
      })
      .catch((loadError: unknown) => {
        if (!cancelled) setError(loadError instanceof Error ? loadError.message : String(loadError));
      });
    return () => {
      cancelled = true;
    };
  }, [loadRequest, server, token]);

  useEffect(
    () =>
      subscribeAutomationRuns({
        onRun: ({ run, summary }) =>
          setAutomations((current) =>
            current?.map((automation) => (automation.id === run.automation_id ? { ...automation, summary } : automation)) ?? null,
          ),
        onResync: () => setLoadRequest((request) => request + 1),
      }),
    [subscribeAutomationRuns],
  );

  const upsert = useCallback((automation: Automation) => {
    setAutomations((current) => {
      if (!current) return [automation];
      const index = current.findIndex((entry) => entry.id === automation.id);
      return index === -1 ? [...current, automation] : current.with(index, automation);
    });
  }, []);

  const remove = useCallback((automationId: string) => {
    setAutomations((current) => current?.filter((automation) => automation.id !== automationId) ?? null);
  }, []);

  return { automations, error, upsert, remove };
}

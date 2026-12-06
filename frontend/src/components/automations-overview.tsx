"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Loader2, Plus, Workflow } from "lucide-react";
import { useTranslations } from "next-intl";
import { AutomationCard } from "@/components/automation-card";
import { runAutomation, updateAutomation } from "@/lib/api";
import { definitionOf } from "@/lib/automations";
import type { Automation } from "@/lib/types";

export const NEW_AUTOMATION_HREF = "/automations?new";

/** Re-renders every minute, so "in 5 minutes" and "2 hours ago" stay true while the page is open. */
export function useMinuteClock(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const interval = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(interval);
  }, []);
  return now;
}

/** One card per automation; a card's switch and run button act at once, anything else opens its page. */
export function AutomationsOverview({
  server,
  token,
  automations,
  loadError,
  onChanged,
}: {
  server: string;
  token: string;
  automations: Automation[] | null;
  loadError: string | null;
  /** An automation as the server answered a change to it. */
  onChanged: (automation: Automation) => void;
}) {
  const t = useTranslations("automations");
  const tNav = useTranslations("navigation");
  const now = useMinuteClock();
  const [error, setError] = useState<string | null>(null);

  async function report<T>(action: Promise<T>, failure: string): Promise<T> {
    setError(null);
    try {
      return await action;
    } catch (actionError) {
      setError(actionError instanceof Error ? actionError.message : failure);
      throw actionError;
    }
  }

  const running = automations?.filter((automation) => automation.summary.recent_runs[0]?.outcome === "running").length ?? 0;
  const active = automations?.filter((automation) => automation.enabled).length ?? 0;

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <header className="flex flex-wrap items-center gap-4 px-5 pt-6 pb-5 sm:px-8 sm:pt-8">
        <div className="min-w-0 flex-1">
          <h1 className="text-2xl font-semibold tracking-tight">{tNav("automations")}</h1>
          {automations && automations.length > 0 ? (
            <p className="mt-1 text-sm text-muted-foreground">
              {[
                t("overview.count", { count: automations.length }),
                t("overview.active", { count: active }),
                ...(running > 0 ? [t("overview.running", { count: running })] : []),
              ].join(" · ")}
            </p>
          ) : null}
        </div>
        {automations && automations.length > 0 ? (
          <Link
            href={NEW_AUTOMATION_HREF}
            className="inline-flex h-10 items-center gap-2 rounded-lg bg-primary px-4 text-sm font-semibold text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
          >
            <Plus className="h-4 w-4" aria-hidden="true" />
            {t("actions.new")}
          </Link>
        ) : null}
      </header>
      {error ?? loadError ? (
        <p role="alert" className="mx-5 mb-4 rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive sm:mx-8">
          {error ?? loadError}
        </p>
      ) : null}
      {automations === null ? (
        loadError ? null : (
          <p className="flex items-center gap-2 px-5 text-sm text-muted-foreground sm:px-8">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            {t("loading")}
          </p>
        )
      ) : automations.length === 0 ? (
        <div className="mx-5 flex flex-col items-center gap-3 rounded-2xl bg-surface px-6 py-12 text-center sm:mx-8">
          <Workflow className="h-8 w-8 text-muted-foreground" aria-hidden="true" />
          <p className="max-w-md text-sm text-muted-foreground">{t("empty.noAutomations")}</p>
          <Link
            href={NEW_AUTOMATION_HREF}
            className="inline-flex h-10 items-center gap-2 rounded-lg bg-primary px-4 text-sm font-semibold text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
          >
            <Plus className="h-4 w-4" aria-hidden="true" />
            {t("empty.createFirst")}
          </Link>
        </div>
      ) : (
        <div className="grid grid-cols-[repeat(auto-fill,minmax(min(20rem,100%),1fr))] gap-4 px-5 pb-8 sm:px-8">
          {automations.map((automation) => (
            <AutomationCard
              key={automation.id}
              automation={automation}
              now={now}
              onSetEnabled={async (enabled) =>
                onChanged(await report(
                  updateAutomation(server, token, automation.id, { ...definitionOf(automation), enabled }),
                  t("errors.save"),
                ))}
              onRun={async () => {
                // The run's notice brings the card's new summary.
                await report(runAutomation(server, token, automation.id), t("errors.run"));
              }}
            />
          ))}
        </div>
      )}
    </div>
  );
}

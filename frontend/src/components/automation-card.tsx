"use client";

import Link from "next/link";
import { useState } from "react";
import { CircleAlert, CircleCheck, CircleSlash, Clock, Loader2, Play, type LucideIcon } from "lucide-react";
import { useTranslations } from "next-intl";
import { AutomationIcon } from "@/components/automation-icon";
import { useAppLocale } from "@/components/locale-provider";
import { SwitchTrack } from "@/components/switch-row";
import { cronText } from "@/lib/automations";
import { formatAbsoluteTime, formatRelativeTime, formatUpcomingTime } from "@/lib/format-time";
import { formatUsd } from "@/lib/memory";
import type { Automation, AutomationRun, AutomationRunOutcome } from "@/lib/types";
import { cn } from "@/lib/utils";

export function automationHref(automationId: string): string {
  return `/automations?automation=${encodeURIComponent(automationId)}`;
}

/** The order the strip's name counts the outcomes in. */
const OUTCOME_ORDER: AutomationRunOutcome[] = ["ok", "failed", "running", "queued", "cancelled"];

const OUTCOME_ICON: Record<AutomationRunOutcome, LucideIcon> = {
  queued: Clock,
  running: Loader2,
  ok: CircleCheck,
  failed: CircleAlert,
  cancelled: CircleSlash,
};

// A run that went fine is the resting state, so it stays muted; colour marks what needs a look.
const OUTCOME_TEXT: Record<AutomationRunOutcome, string> = {
  queued: "text-muted-foreground",
  running: "text-info",
  ok: "text-muted-foreground",
  failed: "text-destructive",
  cancelled: "text-warning",
};

const OUTCOME_BAR: Record<AutomationRunOutcome, string> = {
  queued: "h-2.5 bg-muted-foreground/40",
  running: "h-3.5 bg-info",
  ok: "h-2.5 bg-muted-foreground/50",
  failed: "h-[1.125rem] bg-destructive",
  cancelled: "h-2.5 bg-warning",
};

type RunCost = { cost_usd: string; equivalent_cost_usd: string };

/** The one figure a cost shows as: the estimate at list price, which counts subscription usage too. */
export function formatRunCost(cost: RunCost, locale: string): string {
  return formatUsd(cost.equivalent_cost_usd, locale);
}

/** The tooltip of that figure: what was billed against the estimate. */
export function runCostTitle(
  cost: RunCost,
  locale: string,
  t: (key: "costTitle", values: { billed: string; estimate: string }) => string,
): string {
  return t("costTitle", { billed: formatUsd(cost.cost_usd, locale), estimate: formatUsd(cost.equivalent_cost_usd, locale) });
}

/** The time a run last changed: its end, its start, or when it was triggered. */
function runTime(run: AutomationRun): string {
  return run.ended_at ?? run.started_at ?? run.triggered_at;
}

/** A run's outcome as icon and word, coloured by the status tokens. */
export function RunOutcome({ outcome, children }: { outcome: AutomationRunOutcome; children?: React.ReactNode }) {
  const t = useTranslations("automations.outcome");
  const Icon = OUTCOME_ICON[outcome];
  return (
    <span className={cn("inline-flex min-w-0 max-w-full items-center gap-1.5 whitespace-nowrap", OUTCOME_TEXT[outcome])}>
      <Icon className={cn("h-3.5 w-3.5 shrink-0", outcome === "running" && "animate-spin")} aria-hidden="true" />
      <span className="truncate">
        {t(outcome)}
        {children}
      </span>
    </span>
  );
}

/** A run's outcome as its icon alone, named for screen readers and in the tooltip. */
export function RunOutcomeIcon({ outcome }: { outcome: AutomationRunOutcome }) {
  const t = useTranslations("automations.outcome");
  const Icon = OUTCOME_ICON[outcome];
  return (
    <span role="img" aria-label={t(outcome)} title={t(outcome)} className={cn("inline-flex shrink-0", OUTCOME_TEXT[outcome])}>
      <Icon className={cn("h-4 w-4", outcome === "running" && "animate-spin")} aria-hidden="true" />
    </span>
  );
}

/** The latest runs as bars, oldest left; the outcome is in each bar's tooltip and in the strip's name, never in colour alone. */
export function RunStrip({ runs }: { runs: AutomationRun[] }) {
  const t = useTranslations("automations");
  const { locale } = useAppLocale();
  if (runs.length === 0) return <span className="text-xs text-muted-foreground">{t("card.noRuns")}</span>;
  const outcomes = OUTCOME_ORDER.flatMap((outcome) => {
    const count = runs.filter((run) => run.outcome === outcome).length;
    return count > 0 ? [t("card.stripOutcome", { count, outcome: t(`outcome.${outcome}`) })] : [];
  });
  return (
    <div
      role="img"
      aria-label={t("card.strip", { count: runs.length, outcomes: outcomes.join(", ") })}
      className="flex h-[1.125rem] items-end gap-1"
    >
      {runs.toReversed().map((run) => (
        <span
          key={run.id}
          title={`${t(`outcome.${run.outcome}`)} · ${formatAbsoluteTime(run.triggered_at, locale)}`}
          className={cn("w-1.5 rounded-full", OUTCOME_BAR[run.outcome])}
        />
      ))}
    </div>
  );
}

/** The trigger in words: the cron expression, how many there are, or that it only runs on demand. */
export function useTriggerText(): (automation: Pick<Automation, "triggers">) => string {
  const t = useTranslations("automations");
  const { locale } = useAppLocale();
  return ({ triggers }) => {
    if (triggers.length === 0) return t("summary.onDemandOnly");
    if (triggers.length > 1) return t("summary.cronTriggerCount", { count: triggers.length });
    try {
      return cronText(triggers[0].expression, locale);
    } catch {
      return triggers[0].expression;
    }
  };
}

export function AutomationCard({
  automation,
  now,
  onSetEnabled,
  onRun,
}: {
  automation: Automation;
  now: number;
  /** Rejects when the change did not go through; the switch then stays as it was. */
  onSetEnabled: (enabled: boolean) => Promise<void>;
  onRun: () => Promise<void>;
}) {
  const t = useTranslations("automations");
  const { locale } = useAppLocale();
  const triggerText = useTriggerText();
  const [pending, setPending] = useState<"enabled" | "run" | null>(null);
  const { summary } = automation;
  const lastRun = summary.recent_runs[0];

  function act(kind: "enabled" | "run", action: () => Promise<void>): void {
    setPending(kind);
    void action()
      .catch(() => {
        // The overview shows the error; the card keeps its state.
      })
      .finally(() => setPending(null));
  }

  return (
    <article
      className={cn(
        "relative flex flex-col gap-4 rounded-2xl bg-surface p-5 transition-colors has-[a:hover]:bg-muted/60",
        !automation.enabled && "opacity-70",
      )}
    >
      <div className="flex items-center gap-2.5">
        <AutomationIcon icon={automation.icon} size={18} className="text-primary" />
        <h2 className="min-w-0 flex-1 truncate text-base font-semibold">
          {/* The link covers the card; the switch and the run button sit above it. */}
          <Link
            href={automationHref(automation.id)}
            className="rounded-sm after:absolute after:inset-0 after:rounded-2xl focus-visible:outline-none focus-visible:after:ring-2 focus-visible:after:ring-ring"
          >
            {automation.name}
          </Link>
        </h2>
        <button
          type="button"
          role="switch"
          aria-checked={automation.enabled}
          aria-label={t("card.enabled", { name: automation.name })}
          title={automation.enabled ? t("card.pause") : t("card.enable")}
          disabled={pending !== null}
          onClick={() => act("enabled", () => onSetEnabled(!automation.enabled))}
          className="relative z-10 rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
        >
          <SwitchTrack checked={automation.enabled} small quiet />
        </button>
      </div>
      <p className="-mt-2 flex min-w-0 items-center gap-2 text-sm text-muted-foreground">
        <Clock className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        <span className="truncate">{triggerText(automation)}</span>
      </p>
      <dl className="grid grid-cols-2 gap-3 text-sm">
        <div className="min-w-0">
          <dt className="text-xs text-muted-foreground">{t("card.nextRun")}</dt>
          <dd className={cn("mt-0.5 truncate", !summary.next_run_at && "text-muted-foreground")}>
            {!automation.enabled
              ? t("paused")
              : summary.next_run_at
                ? formatUpcomingTime(summary.next_run_at, locale, now)
                : "–"}
          </dd>
        </div>
        <div className="min-w-0">
          <dt className="text-xs text-muted-foreground">{t("card.lastRun")}</dt>
          <dd className="mt-0.5">
            {lastRun ? (
              <RunOutcome outcome={lastRun.outcome}>
                {" · "}
                {formatRelativeTime(runTime(lastRun), locale, now, t("card.justNow"))}
              </RunOutcome>
            ) : (
              <span className="text-muted-foreground">{t("card.never")}</span>
            )}
          </dd>
        </div>
      </dl>
      <div className="mt-auto flex items-center gap-3">
        <RunStrip runs={summary.recent_runs} />
        <span className="ml-auto truncate text-xs text-muted-foreground" title={runCostTitle(summary.last_30_days, locale, t)}>
          {t("card.cost", { cost: formatRunCost(summary.last_30_days, locale) })}
        </span>
        <button
          type="button"
          aria-label={t("actions.runNow")}
          title={t("actions.runNow")}
          disabled={pending !== null}
          onClick={() => act("run", onRun)}
          className="relative z-10 -my-2 -mr-2 inline-flex h-10 w-10 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
        >
          {pending === "run" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
        </button>
      </div>
    </article>
  );
}

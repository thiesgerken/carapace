"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { ChartGantt, ExternalLink, Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import type { AutomationRunListener } from "@/components/app-shell-context";
import { formatRunCost, RunOutcome } from "@/components/automation-card";
import { useAppLocale } from "@/components/locale-provider";
import { turnTimelineHref } from "@/components/message";
import { listAutomationRuns } from "@/lib/api";
import { formatAbsoluteTime, formatRelativeTime } from "@/lib/format-time";
import type { Automation, AutomationRun } from "@/lib/types";

/** Runs per page of the history. */
export const RUN_PAGE = 20;

interface RunPages {
  runs: AutomationRun[];
  cursor: string | null;
  hasMore: boolean;
}

/** *runs* with *run* in its place, or added on top as the newest one. */
export function upsertRun(runs: AutomationRun[], run: AutomationRun): AutomationRun[] {
  const index = runs.findIndex((entry) => entry.id === run.id);
  return index === -1 ? [run, ...runs] : runs.with(index, run);
}

/** *page* after *loaded*, without the runs a notice already put on top. */
function appendRuns(loaded: AutomationRun[], page: AutomationRun[]): AutomationRun[] {
  const known = new Set(loaded.map((run) => run.id));
  return [...loaded, ...page.filter((run) => !known.has(run.id))];
}

/** A queue wait shorter than this is the trigger reaching the session, not waiting behind a turn. */
const NOTABLE_WAIT_SECONDS = 5;

type HistoryT = ReturnType<typeof useTranslations<"automations.history">>;

/** Seconds from *from* to *to*, or null when either is missing. */
function secondsBetween(from: string | null, to: string | null): number | null {
  if (!from || !to) return null;
  const seconds = Math.round((Date.parse(to) - Date.parse(from)) / 1000);
  return Number.isNaN(seconds) ? null : Math.max(0, seconds);
}

/** "1 min 12 s", "45 s". */
function formatSeconds(seconds: number, t: HistoryT): string {
  return seconds < 60 ? t("seconds", { seconds }) : t("minutes", { minutes: Math.floor(seconds / 60), seconds: seconds % 60 });
}

/** The automation's runs, newest first, with its 30-day totals above; run notices upsert rows while the page is open. */
export function AutomationRunHistory({
  server,
  token,
  automation,
  now,
  subscribeAutomationRuns,
}: {
  server: string;
  token: string;
  automation: Automation;
  now: number;
  subscribeAutomationRuns: (listener: AutomationRunListener) => () => void;
}) {
  const t = useTranslations("automations");
  const tHistory = useTranslations("automations.history");
  const { locale } = useAppLocale();
  const [pages, setPages] = useState<RunPages | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadRequest, setLoadRequest] = useState(0);
  const automationId = automation.id;

  useEffect(() => {
    let cancelled = false;
    listAutomationRuns(server, token, automationId, { limit: RUN_PAGE })
      .then((page) => {
        if (!cancelled) setPages({ runs: page.items, cursor: page.next_cursor ?? null, hasMore: page.has_more });
      })
      .catch((loadError: unknown) => {
        if (!cancelled) setError(loadError instanceof Error ? loadError.message : String(loadError));
      });
    return () => {
      cancelled = true;
    };
  }, [automationId, loadRequest, server, token]);

  useEffect(
    () =>
      subscribeAutomationRuns({
        onRun: ({ run }) => {
          if (run.automation_id !== automationId) return;
          setPages((current) => (current ? { ...current, runs: upsertRun(current.runs, run) } : current));
        },
        onResync: () => setLoadRequest((request) => request + 1),
      }),
    [automationId, subscribeAutomationRuns],
  );

  const loadMore = useCallback(() => {
    if (!pages?.cursor || loadingMore) return;
    setLoadingMore(true);
    listAutomationRuns(server, token, automationId, { limit: RUN_PAGE, cursor: pages.cursor })
      .then((page) =>
        setPages((current) =>
          current
            ? { runs: appendRuns(current.runs, page.items), cursor: page.next_cursor ?? null, hasMore: page.has_more }
            : current,
        ))
      .catch((loadError: unknown) => setError(loadError instanceof Error ? loadError.message : String(loadError)))
      .finally(() => setLoadingMore(false));
  }, [automationId, loadingMore, pages, server, token]);

  const totals = automation.summary.last_30_days;
  return (
    <section className="flex flex-col gap-3">
      <h2 className="text-sm font-medium text-muted-foreground">
        {t("detail.sections.runs")}
        <span className="font-normal">
          {" · "}
          {tHistory("totals", { runs: totals.runs, failed: totals.failed, cost: formatRunCost(totals, locale, t) })}
        </span>
      </h2>
      {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
      {pages === null ? (
        error ? null : <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" aria-label={t("loading")} />
      ) : pages.runs.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("sections.noInvocations")}</p>
      ) : (
        <div className="-mx-3 overflow-x-auto">
          <table className="w-full min-w-[36rem] border-separate border-spacing-0 text-sm">
            <thead className="text-left text-xs text-muted-foreground">
              <tr>
                <th scope="col" className="px-3 pb-2 font-normal">{tHistory("triggered")}</th>
                <th scope="col" className="px-3 pb-2 font-normal">{tHistory("trigger")}</th>
                <th scope="col" className="px-3 pb-2 font-normal">{tHistory("outcome")}</th>
                <th scope="col" className="px-3 pb-2 font-normal">{tHistory("duration")}</th>
                <th scope="col" className="px-3 pb-2 text-right font-normal">{tHistory("cost")}</th>
                <th scope="col" className="px-3 pb-2"><span className="sr-only">{tHistory("session")}</span></th>
              </tr>
            </thead>
            <tbody>
              {pages.runs.map((run) => (
                <tr key={run.id} className="hover:bg-surface">
                  <td
                    className="rounded-l-lg px-3 py-2.5 whitespace-nowrap text-muted-foreground"
                    title={[
                      formatAbsoluteTime(run.triggered_at, locale),
                      ...(run.started_at ? [tHistory("startedAt", { time: formatAbsoluteTime(run.started_at, locale) })] : []),
                    ].join("\n")}
                  >
                    {formatRelativeTime(run.triggered_at, locale, now, t("card.justNow"))}
                  </td>
                  <td className="px-3 py-2.5 text-muted-foreground">{t(`history.kind.${run.trigger_kind}`)}</td>
                  <td className="px-3 py-2.5"><RunOutcome outcome={run.outcome} /></td>
                  <td className="px-3 py-2.5 whitespace-nowrap text-muted-foreground">
                    <RunTiming run={run} t={tHistory} />
                  </td>
                  <td className="px-3 py-2.5 text-right whitespace-nowrap text-muted-foreground">
                    {run.cost ? formatRunCost(run.cost, locale, t) : "–"}
                  </td>
                  <td className="rounded-r-lg px-3 py-2.5 text-right whitespace-nowrap">
                    {run.turn_id ? (
                      <Link
                        href={turnTimelineHref(run.session_id, run.turn_id)}
                        aria-label={tHistory("turnTimeline")}
                        title={tHistory("turnTimeline")}
                        className="mr-3 inline-flex items-center rounded-sm align-middle text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      >
                        <ChartGantt className="h-3.5 w-3.5" aria-hidden="true" />
                      </Link>
                    ) : null}
                    <Link
                      href={`/?session=${encodeURIComponent(run.session_id)}`}
                      className="inline-flex items-center gap-1.5 rounded-sm text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      {tHistory("openSession")}
                      <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {pages?.hasMore ? (
        <button
          type="button"
          disabled={loadingMore}
          onClick={loadMore}
          className="inline-flex w-fit items-center gap-2 rounded-lg px-2 py-1.5 text-sm text-primary transition-colors hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
        >
          {loadingMore ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : null}
          {t("sections.loadMoreInvocations")}
        </button>
      ) : null}
    </section>
  );
}

/** How long the run took, and below it how long it waited in the session's queue when that was more than a moment. */
function RunTiming({ run, t }: { run: AutomationRun; t: HistoryT }) {
  const took = secondsBetween(run.started_at, run.ended_at);
  const waited = secondsBetween(run.triggered_at, run.started_at);
  return (
    <>
      {took === null ? "–" : formatSeconds(took, t)}
      {waited !== null && waited >= NOTABLE_WAIT_SECONDS ? (
        <span className="block text-xs">{t("waited", { duration: formatSeconds(waited, t) })}</span>
      ) : null}
    </>
  );
}
